import type { RelayApiClient, RelayApiError } from "@/api/client";
import { secureCore } from "@/crypto/secureCore";
import { createUuid } from "@/ids";
import {
  hubEventSchema,
  mobileCommandSchema,
  relayEnvelopeSchema,
} from "@/protocol";
import type {
  HubEvent,
  MobileCommand,
  RelayEnvelope,
  RoutedRelayEnvelope,
} from "@/protocol";
import type { SyncCache } from "./cache";

export interface ActiveRelayWorkspace {
  workspaceId: string;
  hubDeviceId: string;
  mobileDeviceId: string;
  keyId: string;
}

interface CryptoBoundary {
  sealEnvelope: typeof secureCore.sealEnvelope;
  openEnvelope: typeof secureCore.openEnvelope;
  commitOpenedEnvelope: typeof secureCore.commitOpenedEnvelope;
}

interface RelayBoundary {
  sendEncryptedEnvelope: RelayApiClient["sendEncryptedEnvelope"];
  listEvents: RelayApiClient["listEvents"];
  bootstrap: RelayApiClient["bootstrap"];
}

export class SnapshotUnavailableError extends Error {
  readonly code = "snapshot_unavailable";

  constructor() {
    super("本地游标已超出保留期，但电脑尚未生成加密快照");
    this.name = "SnapshotUnavailableError";
  }
}

function commandPath(command: MobileCommand) {
  switch (command.type) {
    case "room.create":
      return "/v1/rooms";
    case "message.send":
      return `/v1/rooms/${encodeURIComponent(command.payload.room_id)}/messages`;
    case "room.archive":
      return `/v1/rooms/${encodeURIComponent(command.payload.room_id)}/archive`;
    case "room.restore":
      return `/v1/rooms/${encodeURIComponent(command.payload.room_id)}/restore`;
    case "agent.pause":
      return `/v1/agents/${encodeURIComponent(command.payload.agent_id)}/pause`;
    case "agent.resume":
      return `/v1/agents/${encodeURIComponent(command.payload.agent_id)}/resume`;
  }
}

function expiry(createdAt: string) {
  return new Date(Date.parse(createdAt) + 7 * 24 * 60 * 60 * 1000)
    .toISOString()
    .replace(".000Z", "Z");
}

function relaySequence(item: RoutedRelayEnvelope) {
  const value = item.envelope.relay_seq;
  if (!value) throw new Error("Relay事件缺少relay_seq");
  return value;
}

export class MobileSyncEngine {
  private syncInFlight: Promise<number> | null = null;
  private readonly pending = new Map<string, Promise<RoutedRelayEnvelope>>();

  constructor(
    private readonly workspace: ActiveRelayWorkspace,
    private readonly api: RelayBoundary,
    private readonly cache: SyncCache,
    private readonly crypto: CryptoBoundary = secureCore,
  ) {}

  sendCommand(commandInput: MobileCommand) {
    const command = mobileCommandSchema.parse(commandInput);
    const existing = this.pending.get(command.operation_id);
    if (existing) return existing;
    const operation = this.sealAndSend(command).finally(() => {
      this.pending.delete(command.operation_id);
    });
    this.pending.set(command.operation_id, operation);
    return operation;
  }

  private async sealAndSend(command: MobileCommand) {
    const createdAt = command.sent_at;
    const envelope = relayEnvelopeSchema.parse(
      await this.crypto.sealEnvelope({
        operationId: command.operation_id,
        envelopeId: createUuid(),
        workspaceId: this.workspace.workspaceId,
        senderDeviceId: this.workspace.mobileDeviceId,
        recipientDeviceId: this.workspace.hubDeviceId,
        kind: "command",
        keyId: this.workspace.keyId,
        plaintextJson: JSON.stringify(command),
        createdAt,
        expiresAt: expiry(createdAt),
      }),
    );
    if (
      envelope.workspace_id !== this.workspace.workspaceId ||
      envelope.sender_device_id !== this.workspace.mobileDeviceId ||
      envelope.recipient_device_id !== this.workspace.hubDeviceId ||
      envelope.kind !== "command"
    ) {
      throw new Error("原生安全模块返回了错误路由的信封");
    }
    return this.api.sendEncryptedEnvelope(commandPath(command), envelope, {
      idempotencyKey: command.operation_id,
      requestId: `${command.operation_id}.request`,
    });
  }

  sync() {
    if (this.syncInFlight) return this.syncInFlight;
    this.syncInFlight = this.pullUntilCurrent().finally(() => {
      this.syncInFlight = null;
    });
    return this.syncInFlight;
  }

  private async pullUntilCurrent() {
    let cursor = await this.cache.getCursor();
    for (let page = 0; page < 100; page += 1) {
      const previousCursor = cursor;
      let response;
      try {
        response = await this.api.listEvents(
          cursor,
          this.workspace.mobileDeviceId,
        );
      } catch (cause) {
        if (
          typeof cause === "object" &&
          cause !== null &&
          "code" in cause &&
          (cause as RelayApiError).code === "snapshot_required"
        ) {
          cursor = await this.recoverSnapshot();
          continue;
        }
        throw cause;
      }
      for (const item of response.events) {
        const seq = relaySequence(item);
        await this.applyRoutedEnvelope(item, seq);
        cursor = Math.max(cursor, seq);
      }
      if (response.next_seq > cursor) {
        await this.cache.advanceCursor(response.next_seq);
        cursor = response.next_seq;
      }
      if (cursor >= response.latest_seq) return cursor;
      if (
        response.events.length === 0 &&
        response.next_seq <= previousCursor
      ) {
        cursor = await this.recoverSnapshot();
      }
    }
    throw new Error("Relay补拉超过安全分页上限");
  }

  private async recoverSnapshot() {
    const bootstrap = await this.api.bootstrap(
      undefined,
      this.workspace.mobileDeviceId,
    );
    if (bootstrap.workspace_id !== this.workspace.workspaceId) {
      throw new Error("Relay返回了其他工作区的快照");
    }
    if (!bootstrap.snapshot) throw new SnapshotUnavailableError();
    const seq = relaySequence(bootstrap.snapshot);
    const event = await this.decryptForThisDevice(bootstrap.snapshot.envelope);
    if (!event || event.type !== "snapshot") {
      throw new Error("Bootstrap未返回有效的设备加密快照");
    }
    await this.cache.replaceFromSnapshot(
      seq,
      bootstrap.snapshot.envelope.envelope_id,
      event,
    );
    await this.commitOpenedEnvelope(bootstrap.snapshot.envelope);
    return seq;
  }

  private async applyRoutedEnvelope(item: RoutedRelayEnvelope, seq: number) {
    const envelope = item.envelope;
    if (
      envelope.workspace_id !== this.workspace.workspaceId ||
      envelope.recipient_device_id !== this.workspace.mobileDeviceId ||
      !["event", "snapshot"].includes(envelope.kind)
    ) {
      await this.cache.advanceCursor(seq);
      return;
    }
    if (await this.cache.hasEnvelope(envelope.envelope_id)) {
      await this.cache.advanceCursor(seq);
      return;
    }
    const event = await this.decryptForThisDevice(envelope);
    if (!event) {
      await this.cache.advanceCursor(seq);
      return;
    }
    if (event.type === "snapshot") {
      await this.cache.replaceFromSnapshot(seq, envelope.envelope_id, event);
    } else {
      await this.cache.applyEvent(seq, envelope.envelope_id, event);
    }
    await this.commitOpenedEnvelope(envelope);
  }

  private commitOpenedEnvelope(envelope: RelayEnvelope) {
    return this.crypto.commitOpenedEnvelope({
      workspaceId: envelope.workspace_id,
      senderDeviceId: envelope.sender_device_id,
      deviceCounter: envelope.device_counter,
    });
  }

  private async decryptForThisDevice(
    envelope: RelayEnvelope,
  ): Promise<HubEvent | null> {
    if (Date.parse(envelope.expires_at) <= Date.now()) return null;
    const opened = await this.crypto.openEnvelope(envelope);
    if (
      opened.senderDeviceId !== envelope.sender_device_id ||
      opened.deviceCounter !== envelope.device_counter
    ) {
      throw new Error("解密结果与信封身份不一致");
    }
    let value: unknown;
    try {
      value = JSON.parse(opened.plaintextJson);
    } catch {
      throw new Error("Hub事件不是有效JSON");
    }
    return hubEventSchema.parse(value);
  }
}
