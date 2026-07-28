import { createMutationId } from "./api";

export class MutationGate {
  private readonly inFlight = new Map<string, Promise<unknown>>();
  private readonly retryKeys = new Map<string, string>();

  isRunning(operation: string) {
    return this.inFlight.has(operation);
  }

  keyFor(operation: string) {
    let key = this.retryKeys.get(operation);
    if (!key) {
      const safePrefix =
        operation
          .replace(/[^A-Za-z0-9_.:-]/g, ".")
          .replace(/\.{2,}/g, ".")
          .slice(0, 96) || "ui";
      key = createMutationId(safePrefix);
      this.retryKeys.set(operation, key);
    }
    return key;
  }

  run<T>(
    operation: string,
    action: (idempotencyKey: string) => Promise<T>,
  ): Promise<T> {
    const existing = this.inFlight.get(operation) as Promise<T> | undefined;
    if (existing) return existing;

    const key = this.keyFor(operation);
    const pending = action(key)
      .then((result) => {
        this.retryKeys.delete(operation);
        return result;
      })
      .finally(() => {
        this.inFlight.delete(operation);
      });
    this.inFlight.set(operation, pending);
    return pending;
  }

  reset(operation: string) {
    if (!this.inFlight.has(operation)) {
      this.retryKeys.delete(operation);
    }
  }
}
