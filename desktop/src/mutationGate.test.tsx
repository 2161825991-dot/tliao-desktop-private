import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { MutationGate } from "./mutationGate";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("MutationGate", () => {
  it("coalesces fifty same-frame user clicks into one write", async () => {
    const pending = deferred<void>();
    const write = vi.fn((_key: string) => pending.promise);

    function Harness() {
      const gate = useRef(new MutationGate());
      return (
        <button
          onClick={() => {
            void gate.current.run("message.send:42", write);
          }}
          type="button"
        >
          发送
        </button>
      );
    }

    render(<Harness />);
    const button = screen.getByRole("button", { name: "发送" });
    const user = userEvent.setup();
    for (let index = 0; index < 50; index += 1) {
      await user.click(button);
    }

    expect(write).toHaveBeenCalledTimes(1);
    const firstKey = write.mock.calls[0][0];
    expect(firstKey).toMatch(/^message\.send:42\./);
    pending.resolve();
    await pending.promise;
  });

  it("keeps the same key for a retry after failure and rotates after success", async () => {
    const gate = new MutationGate();
    const keys: string[] = [];
    await expect(
      gate.run("task.create", async (key) => {
        keys.push(key);
        throw new Error("timeout");
      }),
    ).rejects.toThrow("timeout");

    await gate.run("task.create", async (key) => {
      keys.push(key);
    });
    await gate.run("task.create", async (key) => {
      keys.push(key);
    });

    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it("allows unrelated operations to run independently", async () => {
    const gate = new MutationGate();
    const first = deferred<void>();
    const second = deferred<void>();
    const firstWrite = vi.fn(() => first.promise);
    const secondWrite = vi.fn(() => second.promise);

    const firstRequest = gate.run("agent.rename:one", firstWrite);
    const secondRequest = gate.run("task.archive:two", secondWrite);

    expect(firstWrite).toHaveBeenCalledTimes(1);
    expect(secondWrite).toHaveBeenCalledTimes(1);
    expect(gate.isRunning("agent.rename:one")).toBe(true);
    expect(gate.isRunning("task.archive:two")).toBe(true);

    first.resolve();
    second.resolve();
    await Promise.all([firstRequest, secondRequest]);
  });

  it("keeps long localized operation names within the Hub key contract", () => {
    const gate = new MutationGate();
    const key = gate.keyFor(
      `task.create:${"中文标题".repeat(40)}:${Array.from(
        { length: 12 },
        (_value, index) => `agent-${index.toString().padStart(3, "0")}`,
      ).join(",")}`,
    );

    expect(key.length).toBeLessThanOrEqual(160);
    expect(key).toMatch(/^[A-Za-z0-9_.:-]+$/);
  });
});
