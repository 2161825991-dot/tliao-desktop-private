import * as Crypto from "expo-crypto";
import {
  apiErrorSchema,
  bootstrapResponseSchema,
  eventPageSchema,
  pairingClaimResultSchema,
  relayEnvelopeSchema,
} from "@/protocol";
import type {
  PairingQrPayload,
  RelayEnvelope,
  RoutedRelayEnvelope,
} from "@/protocol";
import { secureCore } from "@/crypto/secureCore";
import { createMutationId } from "@/ids";
import type {
  Agent,
  Bootstrap,
  ChatMessage,
  Device,
  Page,
  PushTokenRegistration,
  Room,
  TokenBundle,
} from "@/types";
import type { SessionStore } from "@/storage/sessionStore";

type FetchLike = typeof fetch;

export interface MutationContext {
  idempotencyKey: string;
  requestId?: string;
  deviceId?: string;
  deviceCounter?: number;
  deviceSignature?: string;
}

export class RelayApiError extends Error {
  readonly code: string;
  readonly requestId: string;
  readonly status: number;

  constructor(input: {
    code: string;
    message: string;
    requestId: string;
    status: number;
  }) {
    super(input.message);
    this.name = "RelayApiError";
    this.code = input.code;
    this.requestId = input.requestId;
    this.status = input.status;
  }
}

interface RequestOptions {
  method?: "GET" | "POST" | "DELETE";
  body?: unknown;
  authenticated?: boolean;
  mutation?: MutationContext;
  signal?: AbortSignal;
  timeoutMs?: number;
  serializedBody?: string;
}

export class RelayApiClient {
  private tokens: TokenBundle | null = null;
  private persistedRefreshToken: string | null = null;
  private refreshTokenLoaded = false;
  private refreshInFlight: Promise<TokenBundle> | null = null;

  constructor(
    private readonly baseUrl: string,
    private readonly sessionStore: SessionStore,
    private readonly fetchImpl: FetchLike = fetch,
  ) {}

  private async loadPersistedRefreshToken() {
    if (!this.refreshTokenLoaded) {
      this.persistedRefreshToken =
        await this.sessionStore.loadRefreshToken();
      this.refreshTokenLoaded = true;
    }
    return this.persistedRefreshToken;
  }

  async hasSession() {
    if (!(await this.loadPersistedRefreshToken())) return false;
    try {
      await this.refresh();
      return true;
    } catch {
      return false;
    }
  }

  private async replaceTokens(tokens: TokenBundle) {
    this.tokens = tokens;
    this.persistedRefreshToken = tokens.refresh_token;
    this.refreshTokenLoaded = true;
    await this.sessionStore.saveRefreshToken(tokens.refresh_token);
  }

  async clearSession() {
    this.tokens = null;
    this.persistedRefreshToken = null;
    this.refreshTokenLoaded = true;
    await this.sessionStore.clear();
  }

  private cryptoRequired(): RelayApiError {
    return new RelayApiError({
      code: "native_crypto_required",
      message: "安全加密模块尚未安装，已阻止发送或读取聊天明文",
      requestId: createMutationId("crypto"),
      status: 0,
    });
  }

  private async refresh() {
    if (this.refreshInFlight) return this.refreshInFlight;
    this.refreshInFlight = (async () => {
      const refreshToken =
        this.tokens?.refresh_token || (await this.loadPersistedRefreshToken());
      if (!refreshToken) {
        throw new RelayApiError({
          code: "session_expired",
          message: "登录已过期，请重新登录",
          requestId: createMutationId("request"),
          status: 401,
        });
      }
      const next = await this.request<TokenBundle>("/v1/auth/refresh", {
        method: "POST",
        authenticated: false,
        body: { refresh_token: refreshToken },
        mutation: {
          idempotencyKey: createMutationId("auth.refresh"),
        },
      });
      await this.replaceTokens(next);
      return next;
    })();
    try {
      return await this.refreshInFlight;
    } catch (error) {
      await this.clearSession();
      throw error;
    } finally {
      this.refreshInFlight = null;
    }
  }

  private async request<T>(path: string, options: RequestOptions = {}) {
    const {
      method = "GET",
      body,
      authenticated = true,
      mutation,
      signal,
      timeoutMs = 20_000,
      serializedBody,
    } = options;
    const requestId = mutation?.requestId || createMutationId("request");
    const idempotencyKey = mutation?.idempotencyKey;

    const execute = async (allowRefresh: boolean): Promise<T> => {
      let current = authenticated ? this.tokens : null;
      if (authenticated && !current?.access_token) {
        current = await this.refresh();
      }
      const headers = new Headers({
        Accept: "application/json",
        "X-Request-ID": requestId,
      });
      if (authenticated) {
        if (!current?.access_token) {
          throw new RelayApiError({
            code: "not_authenticated",
            message: "请先登录",
            requestId,
            status: 401,
          });
        }
        headers.set("Authorization", `Bearer ${current.access_token}`);
      }
      if (method !== "GET") {
        if (!idempotencyKey) {
          throw new Error(`写请求 ${path} 缺少 Idempotency-Key`);
        }
        headers.set("Idempotency-Key", idempotencyKey);
        headers.set("Content-Type", "application/json");
      }
      if (mutation?.deviceCounter != null) {
        headers.set("X-Device-Counter", String(mutation.deviceCounter));
      }
      if (mutation?.deviceId) {
        headers.set("X-Device-ID", mutation.deviceId);
      }
      if (mutation?.deviceSignature) {
        headers.set("X-Device-Signature", mutation.deviceSignature);
      }

      const controller = new AbortController();
      let didTimeout = false;
      const abortFromCaller = () => controller.abort(signal?.reason);
      if (signal?.aborted) abortFromCaller();
      else signal?.addEventListener("abort", abortFromCaller, { once: true });
      const timeout = setTimeout(() => {
        didTimeout = true;
        controller.abort();
      }, Math.max(1, timeoutMs));

      let response: Response;
      try {
        const requestInit: RequestInit = {
          method,
          headers,
          signal: controller.signal,
          cache: "no-store",
        };
        if (method !== "GET") {
          requestInit.body = serializedBody ?? JSON.stringify(body ?? {});
        }
        response = await this.fetchImpl(`${this.baseUrl}${path}`, requestInit);
      } catch (cause) {
        if (didTimeout) {
          throw new RelayApiError({
            code: "request_timeout",
            message: "网络请求超时，请稍后重试",
            requestId,
            status: 0,
          });
        }
        throw cause;
      } finally {
        clearTimeout(timeout);
        signal?.removeEventListener("abort", abortFromCaller);
      }

      if (response.status === 401 && authenticated && allowRefresh) {
        await this.refresh();
        return execute(false);
      }
      if (response.status === 204) return undefined as T;

      const payload: unknown = await response.json().catch(() => null);
      if (!response.ok) {
        const parsed = apiErrorSchema.safeParse(payload);
        if (parsed.success) {
          throw new RelayApiError({
            code: parsed.data.error.code,
            message: parsed.data.error.message,
            requestId: parsed.data.request_id,
            status: response.status,
          });
        }
        throw new RelayApiError({
          code: "invalid_server_response",
          message:
            response.status === 429
              ? "操作过于频繁，请稍后重试"
              : response.status >= 500
                ? "服务暂时不可用，请稍后重试"
                : "服务器返回了无法识别的错误",
          requestId,
          status: response.status,
        });
      }
      return payload as T;
    };

    return execute(true);
  }

  requestEmailCode(email: string) {
    return this.request<{ cooldown_seconds: number; expires_in: number }>(
      "/v1/auth/email/request-code",
      {
        method: "POST",
        authenticated: false,
        body: { email },
        mutation: {
          idempotencyKey: createMutationId("auth.request-code"),
        },
      },
    );
  }

  async verifyEmail(email: string, code: string) {
    const tokens = await this.request<TokenBundle>("/v1/auth/email/verify", {
      method: "POST",
      authenticated: false,
      body: { email, code },
      mutation: { idempotencyKey: createMutationId("auth.verify") },
    });
    await this.replaceTokens(tokens);
    return tokens;
  }

  async logout() {
    try {
      const refreshToken =
        this.tokens?.refresh_token || (await this.loadPersistedRefreshToken());
      if (!refreshToken) return;
      await this.request<void>("/v1/auth/logout", {
        method: "POST",
        body: { refresh_token: refreshToken },
        mutation: { idempotencyKey: createMutationId("auth.logout") },
      });
    } finally {
      await this.clearSession();
    }
  }

  async deleteAccount(mutation: MutationContext) {
    await this.request<void>("/v1/account", {
      method: "DELETE",
      body: {},
      mutation,
    });
    await this.clearSession();
  }

  claimPairing(
    qr: PairingQrPayload,
    identity: {
      deviceId: string;
      displayName: string;
      signingPublicKey: string;
      encryptionPublicKey: string;
    },
    mutation: MutationContext,
  ) {
    return this.request<unknown>("/v1/pairings/claim", {
      method: "POST",
      mutation,
      body: {
        pairing_id: qr.pairing_id,
        nonce: qr.nonce,
        hub_signature: qr.hub_signature,
        device_id: identity.deviceId,
        display_name: identity.displayName,
        signing_public_key: identity.signingPublicKey,
        encryption_public_key: identity.encryptionPublicKey,
      },
    }).then((value) => pairingClaimResultSchema.parse(value));
  }

  async sendEncryptedEnvelope(
    path: string,
    envelopeInput: RelayEnvelope,
    mutation: MutationContext,
  ): Promise<RoutedRelayEnvelope> {
    const envelope = relayEnvelopeSchema.parse(envelopeInput);
    const requestId = mutation.requestId || createMutationId("request");
    const idempotencyKey = mutation.idempotencyKey;
    if (!idempotencyKey) {
      throw new Error(`写请求 ${path} 缺少 Idempotency-Key`);
    }
    const serializedBody = JSON.stringify(envelope);
    const bodySha256 = await Crypto.digestStringAsync(
      Crypto.CryptoDigestAlgorithm.SHA256,
      serializedBody,
      { encoding: Crypto.CryptoEncoding.HEX },
    );
    const deviceSignature = await secureCore.signRequest({
      method: "POST",
      path,
      requestId,
      idempotencyKey,
      deviceCounter: envelope.device_counter,
      bodySha256,
    });
    const response = await this.request<{
      ok: true;
      created: boolean;
      item: RoutedRelayEnvelope;
    }>(path, {
      method: "POST",
      body: envelope,
      serializedBody,
      mutation: {
        ...mutation,
        requestId,
        deviceId: envelope.sender_device_id,
        deviceCounter: envelope.device_counter,
        deviceSignature,
      },
    });
    return eventPageSchema.shape.events.element.parse(response.item);
  }

  bootstrap(signal?: AbortSignal, deviceId?: string) {
    const query = deviceId
      ? `?device_id=${encodeURIComponent(deviceId)}`
      : "";
    return this.request<unknown>(`/v1/bootstrap${query}`, {
      ...(signal ? { signal } : {}),
    }).then((value) => bootstrapResponseSchema.parse(value));
  }

  listEvents(afterSeq: number, deviceId: string, signal?: AbortSignal) {
    return this.request<unknown>(
      `/v1/events?after_seq=${Math.max(0, afterSeq)}&device_id=${encodeURIComponent(deviceId)}`,
      signal ? { signal } : {},
    ).then((value) => eventPageSchema.parse(value));
  }

  async listRooms(archived = false, signal?: AbortSignal): Promise<Room[]> {
    void archived;
    void signal;
    throw this.cryptoRequired();
  }

  createRoom(title: string, participants: string[], mutation: MutationContext) {
    void title;
    void participants;
    void mutation;
    return Promise.reject(this.cryptoRequired()) as Promise<{ room: Room }>;
  }

  async listMessages(
    roomId: string,
    before?: string,
    signal?: AbortSignal,
  ): Promise<Page<ChatMessage>> {
    void roomId;
    void before;
    void signal;
    throw this.cryptoRequired();
  }

  sendMessage(
    roomId: string,
    content: string,
    clientMessageId: string,
    mutation: MutationContext,
  ) {
    void roomId;
    void content;
    void clientMessageId;
    void mutation;
    return Promise.reject(this.cryptoRequired()) as Promise<{
      message: ChatMessage;
    }>;
  }

  async listAgents(signal?: AbortSignal): Promise<Agent[]> {
    void signal;
    throw this.cryptoRequired();
  }

  setAgentEnabled(
    agentId: string,
    enabled: boolean,
    mutation: MutationContext,
  ) {
    void agentId;
    void enabled;
    void mutation;
    return Promise.reject(this.cryptoRequired()) as Promise<{ agent: Agent }>;
  }

  async listDevices(signal?: AbortSignal) {
    const result = await this.request<{ devices: Device[] }>("/v1/devices", {
      ...(signal ? { signal } : {}),
    });
    return result.devices;
  }

  revokeDevice(deviceId: string, mutation: MutationContext) {
    return this.request<void>(`/v1/devices/${encodeURIComponent(deviceId)}`, {
      method: "DELETE",
      body: {},
      mutation,
    });
  }

  registerPushToken(
    registration: PushTokenRegistration,
    mutation: MutationContext,
  ) {
    return this.request<void>("/v1/push-tokens", {
      method: "POST",
      body: registration,
      mutation,
    });
  }
}
