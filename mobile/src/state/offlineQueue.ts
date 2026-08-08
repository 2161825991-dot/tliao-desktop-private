import { create } from "zustand";
import { createMutationId } from "@/ids";

export type QueueStatus =
  | "queued"
  | "sending"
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
  items: QueuedMessage[];
  enqueue(roomId: string, content: string): QueuedMessage;
  transition(id: string, status: QueueStatus, error?: string): void;
  expire(now?: number): void;
  removeDelivered(): void;
}

export const useOfflineQueue = create<QueueState>((set) => ({
  items: [],
  enqueue(roomId, content) {
    const item = makeQueuedMessage(roomId, content);
    set((state) => ({ items: [...state.items, item] }));
    return item;
  },
  transition(id, status, error) {
    set((state) => ({
      items: state.items.map((item) =>
        item.id === id ? transitionQueuedMessage(item, status, error) : item,
      ),
    }));
  },
  expire(now = Date.now()) {
    set((state) => ({
      items: state.items.map((item) =>
        Date.parse(item.expiresAt) <= now &&
        item.status !== "delivered" &&
        item.status !== "expired"
          ? { ...item, status: "expired", error: "离线消息已超过7天" }
          : item,
      ),
    }));
  },
  removeDelivered() {
    set((state) => ({
      items: state.items.filter((item) => item.status !== "delivered"),
    }));
  },
}));
