import type { HubEvent } from "@/protocol";
import type { Agent, ChatMessage, Room } from "@/types";

export interface SyncSnapshot {
  cursor: number;
  rooms: Room[];
  agents: Agent[];
  messages: ChatMessage[];
  commandResults: Record<string, unknown>;
}

export interface SyncCache {
  getCursor(): Promise<number>;
  hasEnvelope(envelopeId: string): Promise<boolean>;
  advanceCursor(relaySeq: number): Promise<void>;
  applyEvent(
    relaySeq: number,
    envelopeId: string,
    event: HubEvent,
  ): Promise<void>;
  replaceFromSnapshot(
    relaySeq: number,
    envelopeId: string,
    event: HubEvent & { type: "snapshot" },
  ): Promise<void>;
  read(): SyncSnapshot;
  subscribe(listener: () => void): () => void;
}

export interface SyncCacheCheckpoint extends SyncSnapshot {
  seenEnvelopeIds: string[];
}

function text(value: unknown, fallback = "") {
  return typeof value === "string" ? value : fallback;
}

function identifier(value: unknown) {
  if (typeof value === "string") return value;
  if (typeof value === "number" && Number.isSafeInteger(value)) {
    return String(value);
  }
  return "";
}

function nullableText(value: unknown) {
  return typeof value === "string" ? value : null;
}

function roomFromRecord(value: Record<string, unknown>, sentAt: string): Room {
  const id = identifier(value.room_id ?? value.id);
  if (!id) throw new Error("房间事件缺少room_id");
  const agentIds = Array.isArray(value.agent_ids)
    ? value.agent_ids.filter((item): item is string => typeof item === "string")
    : Array.isArray(value.participants)
      ? value.participants.filter(
          (item): item is string => typeof item === "string",
        )
      : [];
  return {
    id,
    title: text(value.title, "未命名会话"),
    status: text(value.status, "open"),
    participants: agentIds,
    archived_at: nullableText(value.archived_at),
    created_at: text(value.created_at, sentAt),
    updated_at: text(value.updated_at, sentAt),
  };
}

function agentFromRecord(value: Record<string, unknown>): Agent {
  const id = text(value.agent_id || value.id);
  if (!id) throw new Error("Agent事件缺少agent_id");
  const name = text(value.name);
  const role = text(value.role);
  const lastSeenAt = text(value.last_seen_at);
  return {
    id,
    ...(name ? { name } : {}),
    ...(role ? { role } : {}),
    status: text(value.status, "unknown"),
    enabled: value.enabled === true || value.enabled === 1,
    ...(lastSeenAt ? { last_seen_at: lastSeenAt } : {}),
  };
}

function messageFromRecord(
  value: Record<string, unknown>,
  sentAt: string,
): ChatMessage {
  const messageId = identifier(value.message_id ?? value.id);
  const roomId = identifier(value.room_id ?? value.task_id);
  if (!messageId || !roomId) throw new Error("消息事件缺少消息或房间编号");
  const toAgent = text(value.to_agent || value.to);
  const clientMessageId = text(value.client_message_id);
  return {
    message_id: messageId,
    room_id: roomId,
    sender: text(value.sender || value.from, "unknown"),
    ...(toAgent ? { to_agent: toAgent } : {}),
    type: text(value.type, "chat.message"),
    content: text(value.content),
    status: text(value.status, "sent"),
    created_at: text(value.created_at, sentAt),
    ...(clientMessageId ? { client_message_id: clientMessageId } : {}),
  };
}

export class MemorySyncCache implements SyncCache {
  private cursor = 0;
  private readonly seen = new Set<string>();
  private rooms = new Map<string, Room>();
  private agents = new Map<string, Agent>();
  private messages = new Map<string, ChatMessage>();
  private commandResults: Record<string, unknown> = {};
  private readonly listeners = new Set<() => void>();

  constructor(initial?: SyncSnapshot) {
    if (initial) this.restore({ ...initial, seenEnvelopeIds: [] }, false);
  }

  async getCursor() {
    return this.cursor;
  }

  async hasEnvelope(envelopeId: string) {
    return this.seen.has(envelopeId);
  }

  async advanceCursor(relaySeq: number) {
    if (relaySeq > this.cursor) {
      this.cursor = relaySeq;
      this.notify();
    }
  }

  private project(event: HubEvent) {
    if (event.type === "room.upsert") {
      const room = roomFromRecord(event.payload.room, event.sent_at);
      this.rooms.set(room.id, room);
    } else if (event.type === "message.upsert") {
      const message = messageFromRecord(event.payload.message, event.sent_at);
      this.messages.set(message.message_id, message);
    } else if (event.type === "agent.upsert") {
      const agent = agentFromRecord(event.payload.agent);
      this.agents.set(agent.id, agent);
    } else if (event.type === "command.result") {
      this.commandResults = {
        ...this.commandResults,
        [event.payload.command_operation_id]: event.payload,
      };
    }
  }

  async applyEvent(relaySeq: number, envelopeId: string, event: HubEvent) {
    if (!this.seen.has(envelopeId)) {
      this.project(event);
      this.seen.add(envelopeId);
    }
    this.cursor = Math.max(this.cursor, relaySeq);
    this.notify();
  }

  async replaceFromSnapshot(
    relaySeq: number,
    envelopeId: string,
    event: HubEvent & { type: "snapshot" },
  ) {
    this.rooms = new Map(
      event.payload.rooms.map((item) => {
        const room = roomFromRecord(item, event.sent_at);
        return [room.id, room];
      }),
    );
    this.agents = new Map(
      event.payload.agents.map((item) => {
        const agent = agentFromRecord(item);
        return [agent.id, agent];
      }),
    );
    this.messages = new Map(
      event.payload.messages.map((item) => {
        const message = messageFromRecord(item, event.sent_at);
        return [message.message_id, message];
      }),
    );
    this.seen.clear();
    this.seen.add(envelopeId);
    this.cursor = relaySeq;
    this.notify();
  }

  read(): SyncSnapshot {
    return {
      cursor: this.cursor,
      rooms: [...this.rooms.values()].sort((a, b) =>
        b.updated_at.localeCompare(a.updated_at),
      ),
      agents: [...this.agents.values()].sort((a, b) =>
        (a.name || a.id).localeCompare(b.name || b.id),
      ),
      messages: [...this.messages.values()].sort((a, b) =>
        a.created_at.localeCompare(b.created_at),
      ),
      commandResults: { ...this.commandResults },
    };
  }

  subscribe(listener: () => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  checkpoint(): SyncCacheCheckpoint {
    return { ...this.read(), seenEnvelopeIds: [...this.seen] };
  }

  restore(checkpoint: SyncCacheCheckpoint, notify = true) {
    this.cursor = checkpoint.cursor;
    this.rooms = new Map(checkpoint.rooms.map((item) => [item.id, item]));
    this.agents = new Map(checkpoint.agents.map((item) => [item.id, item]));
    this.messages = new Map(
      checkpoint.messages.map((item) => [item.message_id, item]),
    );
    this.commandResults = { ...checkpoint.commandResults };
    this.seen.clear();
    checkpoint.seenEnvelopeIds.forEach((item) => this.seen.add(item));
    if (notify) this.notify();
  }

  private notify() {
    for (const listener of this.listeners) listener();
  }
}
