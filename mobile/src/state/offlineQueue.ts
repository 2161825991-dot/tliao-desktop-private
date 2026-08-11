import { create } from "zustand";
import { createMutationId } from "@/ids";
import { encryptedCache } from "@/storage/encryptedCache";

export type QueueStatus =
  | "queued"
  | "sending"
  | "awaiting"
  | "delivered"
  | "failed"
  | "expired";

export interface QueuedMessage {
  id: string;
  roomId: string;
  content: string;
  clientMessageId: string;
  idempotencyKey: string;
  status: QueueStatus;
  attempts: number;
  createdAt: string;
  expiresAt: string;
  error?: string;
}

export function makeQueuedMessage(
  roomId: string,
  content: string,
  now = new Date(),
): QueuedMessage {
  const clientMessageId = createMutationId("message");
  return {
    id: clientMessageId,
    roomId,
    content,
    clientMessageId,
    idempotencyKey: clientMessageId,
    status: "queued",
    attempts: 0,
    createdAt: now.toISOString(),
    expiresAt: new Date(now.getTime() + 7 * 24 * 60 * 60 * 1000).toISOString(),
  };
}

export function transitionQueuedMessage(
  message: QueuedMessage,
  status: QueueStatus,
  error?: string,
): QueuedMessage {
  if (message.status === "delivered" || message.status === "expired") {
    return message;
  }
  return {
    ...message,
    status,
    attempts: status === "sending" ? message.attempts + 1 : message.attempts,
    ...(error ? { error } : {}),
  };
}

interface QueueState {
  workspaceId: string | null;
  hydrated: boolean;
  items: QueuedMessage[];
  activate(workspaceId: string): Promise<void>;
  deactivate(): void;
  enqueue(roomId: string, content: string): Promise<QueuedMessage>;
  transition(id: string, status: QueueStatus, error?: string): Promise<void>;
  retry(id: string): Promise<QueuedMessage | null>;
  expire(now?: number): Promise<void>;
  removeDelivered(): Promise<void>;
}

let activationVersion = 0;
let mutationTail: Promise<void> = Promise.resolve();

async function durableMutation<T>(
  mutate: (items: QueuedMessage[]) => { items: QueuedMessage[]; result: T },
): Promise<T> {
  let output!: T;
  let failure: unknown;
  const operation = mutationTail.catch(() => {}).then(async () => {
    const state = useOfflineQueue.getState();
    if (!state.workspaceId || !state.hydrated) {
      throw new Error("离线队列尚未从加密缓存恢复");
    }
    const previous = state.items;
    const next = mutate(previous);
    output = next.result;
    useOfflineQueue.setState({ items: next.items });
    try {
      await encryptedCache.saveQueue(state.workspaceId, next.items);
    } catch (cause) {
      useOfflineQueue.setState({ items: previous });
      failure = cause;
    }
  });
  mutationTail = operation.then(
    () => undefined,
    () => undefined,
  );
  await operation;
  if (failure !== undefined) throw failure;
  return output;
}

export const useOfflineQueue = create<QueueState>((set) => ({
  workspaceId: null,
  hydrated: false,
  items: [],
  async activate(workspaceId) {
    const version = ++activationVersion;
    const items = await encryptedCache.loadQueue(workspaceId);
    if (version !== activationVersion) return;
    const now = Date.now();
    const normalized = items.map((item) =>
      Date.parse(item.expiresAt) <= now &&
      item.status !== "delivered" &&
      item.status !== "expired"
        ? { ...item, status: "expired" as const, error: "离线消息已超过7天" }
        : item.status === "sending"
          ? { ...item, status: "queued" as const }
          : item,
    );
    set({ workspaceId, hydrated: true, items: normalized });
    if (JSON.stringify(normalized) !== JSON.stringify(items)) {
      await encryptedCache.saveQueue(workspaceId, normalized);
    }
  },
  deactivate() {
    activationVersion += 1;
    set({ workspaceId: null, hydrated: false, items: [] });
  },
  enqueue(roomId, content) {
    const item = makeQueuedMessage(roomId, content);
    return durableMutation((items) => ({ items: [...items, item], result: item }));
  },
  transition(id, status, error) {
    return durableMutation((items) => ({
      items: items.map((item) =>
        item.id === id ? transitionQueuedMessage(item, status, error) : item,
      ),
      result: undefined,
    }));
  },
  retry(id) {
    return durableMutation((items) => {
      const previous = items.find((item) => item.id === id);
      if (!previous || !["failed", "expired"].includes(previous.status)) {
        return { items, result: null };
      }
      const replacement = makeQueuedMessage(previous.roomId, previous.content);
      return {
        items: [...items.filter((item) => item.id !== id), replacement],
        result: replacement,
      };
    });
  },
  expire(now = Date.now()) {
    return durableMutation((items) => ({
      items: items.map((item) =>
        Date.parse(item.expiresAt) <= now &&
        item.status !== "delivered" &&
        item.status !== "expired"
          ? { ...item, status: "expired", error: "离线消息已超过7天" }
          : item,
      ),
      result: undefined,
    }));
  },
  removeDelivered() {
    return durableMutation((items) => ({
      items: items.filter((item) => item.status !== "delivered"),
      result: undefined,
    }));
  },
}));
