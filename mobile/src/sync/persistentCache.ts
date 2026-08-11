import type { HubEvent } from "@/protocol";
import { encryptedCache } from "@/storage/encryptedCache";
import {
  MemorySyncCache,
  type SyncCache,
  type SyncSnapshot,
} from "./cache";

export class PersistentSyncCache implements SyncCache {
  private readonly memory: MemorySyncCache;
  private readonly listeners = new Set<() => void>();

  private constructor(
    private readonly workspaceId: string,
    initial: SyncSnapshot | null,
  ) {
    this.memory = new MemorySyncCache(initial || undefined);
  }

  static async open(workspaceId: string) {
    return new PersistentSyncCache(
      workspaceId,
      await encryptedCache.load(workspaceId),
    );
  }

  getCursor() {
    return this.memory.getCursor();
  }

  hasEnvelope(envelopeId: string) {
    return this.memory.hasEnvelope(envelopeId);
  }

  private async durable(mutation: () => Promise<void>) {
    const previous = this.memory.checkpoint();
    await mutation();
    try {
      await encryptedCache.save(this.workspaceId, this.memory.read());
    } catch (cause) {
      this.memory.restore(previous, false);
      throw cause;
    }
    this.notify();
  }

  advanceCursor(relaySeq: number) {
    return this.durable(() => this.memory.advanceCursor(relaySeq));
  }

  applyEvent(relaySeq: number, envelopeId: string, event: HubEvent) {
    return this.durable(() =>
      this.memory.applyEvent(relaySeq, envelopeId, event),
    );
  }

  replaceFromSnapshot(
    relaySeq: number,
    envelopeId: string,
    event: HubEvent & { type: "snapshot" },
  ) {
    return this.durable(() =>
      this.memory.replaceFromSnapshot(relaySeq, envelopeId, event),
    );
  }

  read() {
    return this.memory.read();
  }

  subscribe(listener: () => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private notify() {
    for (const listener of this.listeners) listener();
  }
}
