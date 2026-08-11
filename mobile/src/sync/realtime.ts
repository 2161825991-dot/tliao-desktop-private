import { z } from "zod";
import { secureCore } from "@/crypto/secureCore";

const challengeSchema = z
  .object({
    type: z.literal("auth.challenge"),
    challenge: z.string().min(32).max(256),
    expires_in: z.number().int().min(1).max(30),
  })
  .strict();
const readySchema = z
  .object({
    type: z.literal("ready"),
    workspace_id: z.string().min(1).max(128),
  })
  .strict();
const eventWakeSchema = z
  .object({
    type: z.literal("events"),
    items: z.array(z.unknown()).max(100),
    latest_seq: z.number().int().nonnegative(),
  })
  .strict();

interface SocketEvent {
  data: unknown;
}

interface SocketLike {
  readyState: number;
  onopen: (() => void) | null;
  onmessage: ((event: SocketEvent) => void) | null;
  onerror: (() => void) | null;
  onclose: (() => void) | null;
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

type SocketFactory = (url: string) => SocketLike;

export type RealtimeState = "disconnected" | "connecting" | "connected";

export interface RealtimeOptions {
  relayBaseUrl: string;
  workspaceId: string;
  deviceId: string;
  getCursor(): Promise<number>;
  onWake(): void;
  onState(state: RealtimeState): void;
}

function websocketUrl(baseUrl: string, cursor: number) {
  const url = new URL(baseUrl);
  if (url.protocol === "https:") url.protocol = "wss:";
  else if (url.protocol === "http:") url.protocol = "ws:";
  else throw new Error("Relay实时地址协议无效");
  url.pathname = `${url.pathname.replace(/\/$/, "")}/v1/stream`;
  url.search = "";
  url.searchParams.set("after_seq", String(Math.max(0, cursor)));
  return url.toString();
}

function defaultSocketFactory(url: string): SocketLike {
  return new WebSocket(url) as unknown as SocketLike;
}

export class MobileRealtimeClient {
  private socket: SocketLike | null = null;
  private stopped = true;
  private generation = 0;
  private attempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private watchdogTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    private readonly options: RealtimeOptions,
    private readonly socketFactory: SocketFactory = defaultSocketFactory,
  ) {}

  start() {
    if (!this.stopped) return;
    this.stopped = false;
    this.generation += 1;
    void this.connect(this.generation);
  }

  stop() {
    this.stopped = true;
    this.generation += 1;
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    socket?.close(1000, "client stopped");
    this.options.onState("disconnected");
  }

  private async connect(generation: number) {
    if (this.stopped || generation !== this.generation) return;
    this.options.onState("connecting");
    try {
      const cursor = await this.options.getCursor();
      if (this.stopped || generation !== this.generation) return;
      const socket = this.socketFactory(
        websocketUrl(this.options.relayBaseUrl, cursor),
      );
      this.socket = socket;
      socket.onopen = () => this.armWatchdog(generation);
      socket.onmessage = (event) => {
        void this.handleMessage(generation, socket, event.data).catch(() => {
          socket.close(4400, "invalid realtime message");
        });
      };
      socket.onerror = () => socket.close();
      socket.onclose = () => this.handleClose(generation, socket);
    } catch {
      this.scheduleReconnect(generation);
    }
  }

  private async handleMessage(
    generation: number,
    socket: SocketLike,
    raw: unknown,
  ) {
    if (this.stopped || generation !== this.generation || socket !== this.socket) {
      return;
    }
    if (typeof raw !== "string" || raw.length > 2 * 1024 * 1024) {
      throw new Error("Relay实时消息无效");
    }
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null || !("type" in value)) {
      throw new Error("Relay实时消息无效");
    }
    const type = (value as { type?: unknown }).type;
    if (type === "auth.challenge") {
      const challenge = challengeSchema.parse(value);
      const signature = await secureCore.signWebSocketChallenge(
        challenge.challenge,
        this.options.deviceId,
      );
      if (socket !== this.socket || this.stopped) return;
      socket.send(
        JSON.stringify({ device_id: this.options.deviceId, signature }),
      );
      this.armWatchdog(generation);
      return;
    }
    if (type === "ready") {
      const ready = readySchema.parse(value);
      if (ready.workspace_id !== this.options.workspaceId) {
        throw new Error("Relay实时连接返回了其他工作区");
      }
      this.attempts = 0;
      this.clearWatchdog();
      this.options.onState("connected");
      if (this.pingTimer) clearInterval(this.pingTimer);
      this.pingTimer = setInterval(() => {
        if (socket === this.socket && socket.readyState === 1) {
          socket.send(JSON.stringify({ type: "ping" }));
        }
      }, 20_000);
      return;
    }
    if (type === "events") {
      eventWakeSchema.parse(value);
      this.options.onWake();
      return;
    }
    if (type !== "pong") throw new Error("Relay实时消息类型无效");
  }

  private armWatchdog(generation: number) {
    this.clearWatchdog();
    this.watchdogTimer = setTimeout(() => {
      if (!this.stopped && generation === this.generation) {
        this.socket?.close(4408, "realtime handshake timeout");
      }
    }, 12_000);
  }

  private handleClose(generation: number, socket: SocketLike) {
    if (socket !== this.socket) return;
    this.socket = null;
    this.clearTimers();
    this.options.onState("disconnected");
    this.scheduleReconnect(generation);
  }

  private scheduleReconnect(generation: number) {
    if (this.stopped || generation !== this.generation || this.reconnectTimer) {
      return;
    }
    const delay = Math.min(15_000, 1_000 * 2 ** Math.min(this.attempts, 4));
    this.attempts += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.connect(generation);
    }, delay);
  }

  private clearWatchdog() {
    if (this.watchdogTimer) clearTimeout(this.watchdogTimer);
    this.watchdogTimer = null;
  }

  private clearTimers() {
    this.clearWatchdog();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.reconnectTimer = null;
    this.pingTimer = null;
  }
}

export const realtimeInternalsForTests = { websocketUrl };
