import { requireOptionalNativeModule } from "expo";
import { z } from "zod";
import type { QueuedMessage } from "@/state/offlineQueue";
import type { SyncSnapshot } from "@/sync/cache";

interface NativeLoadResult {
  found: boolean;
  cursor: number;
  payloadJson?: string;
}

interface TliaoEncryptedCacheNative {
  load(workspaceId: string): Promise<NativeLoadResult>;
  save(workspaceId: string, cursor: number, payloadJson: string): Promise<void>;
  clear(workspaceId: string): Promise<void>;
  loadQueue(workspaceId: string): Promise<string>;
  saveQueue(workspaceId: string, payloadJson: string): Promise<void>;
}

const roomSchema = z
  .object({
    id: z.string().min(1),
    title: z.string(),
    status: z.string(),
    participants: z.array(z.string()),
    archived_at: z.string().nullable(),
    created_at: z.string(),
    updated_at: z.string(),
  })
  .strict();
const agentSchema = z
  .object({
    id: z.string().min(1),
    name: z.string().optional(),
    role: z.string().optional(),
    status: z.string(),
    enabled: z.boolean(),
    last_seen_at: z.string().optional(),
  })
  .strict();
const messageSchema = z
  .object({
    message_id: z.string().min(1),
    room_id: z.string().min(1),
    sender: z.string(),
    to_agent: z.string().optional(),
    type: z.string(),
    content: z.string(),
    status: z.string(),
    created_at: z.string(),
    client_message_id: z.string().optional(),
  })
  .strict();
const snapshotSchema = z
  .object({
    cursor: z.number().int().nonnegative(),
    rooms: z.array(roomSchema).max(1_000),
    agents: z.array(agentSchema).max(1_000),
    messages: z.array(messageSchema).max(10_000),
    commandResults: z.record(z.string(), z.unknown()),
  })
  .strict();
const queuedMessageSchema = z
  .object({
    id: z.string().min(1),
    roomId: z.string().min(1),
    content: z.string().min(1).max(100_000),
    clientMessageId: z.string().min(1),
    idempotencyKey: z.string().min(1),
    status: z.enum([
      "queued",
      "sending",
      "awaiting",
      "delivered",
      "failed",
      "expired",
    ]),
    attempts: z.number().int().nonnegative(),
    createdAt: z.string(),
    expiresAt: z.string(),
    error: z.string().optional(),
  })
  .strict();
const queueSchema = z.array(queuedMessageSchema).max(1_000);

export class EncryptedCacheUnavailableError extends Error {
  readonly code = "encrypted_cache_required";

  constructor() {
    super("当前安装包缺少SQLCipher加密缓存，已停止聊天同步");
    this.name = "EncryptedCacheUnavailableError";
  }
}

let injectedForTests: TliaoEncryptedCacheNative | null | undefined;

function nativeModule() {
  if (injectedForTests !== undefined) return injectedForTests;
  return requireOptionalNativeModule<TliaoEncryptedCacheNative>(
    "TliaoEncryptedCache",
  );
}

function requiredModule() {
  const module = nativeModule();
  if (!module) throw new EncryptedCacheUnavailableError();
  return module;
}

function validateWorkspaceId(workspaceId: string) {
  if (!workspaceId || new TextEncoder().encode(workspaceId).length > 128) {
    throw new Error("工作区编号无效");
  }
}

export const encryptedCache = {
  isAvailable: () => nativeModule() !== null,
  async load(workspaceId: string): Promise<SyncSnapshot | null> {
    validateWorkspaceId(workspaceId);
    const result = await requiredModule().load(workspaceId);
    if (!result.found) return null;
    if (!result.payloadJson || result.payloadJson.length > 16 * 1024 * 1024) {
      throw new Error("加密缓存内容已损坏");
    }
    let value: unknown;
    try {
      value = JSON.parse(result.payloadJson);
    } catch {
      throw new Error("加密缓存内容已损坏");
    }
    const parsed = snapshotSchema.parse(value);
    if (parsed.cursor !== result.cursor) {
      throw new Error("加密缓存游标与内容不一致");
    }
    return {
      cursor: parsed.cursor,
      rooms: parsed.rooms,
      agents: parsed.agents.map((agent) => ({
        id: agent.id,
        status: agent.status,
        enabled: agent.enabled,
        ...(agent.name !== undefined ? { name: agent.name } : {}),
        ...(agent.role !== undefined ? { role: agent.role } : {}),
        ...(agent.last_seen_at !== undefined
          ? { last_seen_at: agent.last_seen_at }
          : {}),
      })),
      messages: parsed.messages.map((message) => ({
        message_id: message.message_id,
        room_id: message.room_id,
        sender: message.sender,
        type: message.type,
        content: message.content,
        status: message.status,
        created_at: message.created_at,
        ...(message.to_agent !== undefined
          ? { to_agent: message.to_agent }
          : {}),
        ...(message.client_message_id !== undefined
          ? { client_message_id: message.client_message_id }
          : {}),
      })),
      commandResults: parsed.commandResults,
    };
  },
  async save(workspaceId: string, snapshot: SyncSnapshot) {
    validateWorkspaceId(workspaceId);
    const parsed = snapshotSchema.parse(snapshot);
    const payloadJson = JSON.stringify(parsed);
    if (payloadJson.length > 16 * 1024 * 1024) {
      throw new Error("加密缓存内容超过安全上限");
    }
    await requiredModule().save(workspaceId, parsed.cursor, payloadJson);
  },
  async clear(workspaceId: string) {
    validateWorkspaceId(workspaceId);
    await requiredModule().clear(workspaceId);
  },
  async loadQueue(workspaceId: string): Promise<QueuedMessage[]> {
    validateWorkspaceId(workspaceId);
    const payloadJson = await requiredModule().loadQueue(workspaceId);
    if (payloadJson.length > 16 * 1024 * 1024) {
      throw new Error("加密离线队列已损坏");
    }
    let value: unknown;
    try {
      value = JSON.parse(payloadJson);
    } catch {
      throw new Error("加密离线队列已损坏");
    }
    return queueSchema.parse(value).map((item) => ({
      id: item.id,
      roomId: item.roomId,
      content: item.content,
      clientMessageId: item.clientMessageId,
      idempotencyKey: item.idempotencyKey,
      status: item.status,
      attempts: item.attempts,
      createdAt: item.createdAt,
      expiresAt: item.expiresAt,
      ...(item.error !== undefined ? { error: item.error } : {}),
    }));
  },
  async saveQueue(workspaceId: string, queue: QueuedMessage[]) {
    validateWorkspaceId(workspaceId);
    const payloadJson = JSON.stringify(queueSchema.parse(queue));
    if (payloadJson.length > 16 * 1024 * 1024) {
      throw new Error("加密离线队列超过安全上限");
    }
    await requiredModule().saveQueue(workspaceId, payloadJson);
  },
};

export function setEncryptedCacheForTests(
  module: TliaoEncryptedCacheNative | null | undefined,
) {
  const nodeEnv = (
    globalThis as typeof globalThis & {
      process?: { env?: { NODE_ENV?: string } };
    }
  ).process?.env?.NODE_ENV;
  if (nodeEnv !== "test") {
    throw new Error("加密缓存替换只允许在测试环境使用");
  }
  injectedForTests = module;
}
