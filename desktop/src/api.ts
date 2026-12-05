import { beginAdminSession, type AdminSession } from "./runtime";

const HUB_URL =
  (import.meta.env.VITE_HUB_URL as string | undefined) ||
  "http://127.0.0.1:8765";

let session: (AdminSession & { expiresAt: number }) | null = null;

export function createMutationId(prefix = "ui") {
  const random =
    typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}.${random}`;
}

type AdminRequestInit = RequestInit & {
  idempotencyKey?: string;
  requestId?: string;
  timeoutMs?: number;
};

export interface Task {
  id: number;
  title: string;
  text?: string;
  role?: string;
  status: string;
  priority?: string;
  participants?: string;
  room_type?: string;
  archived_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  message_id: string;
  task_id: number;
  sender: string;
  to_agent?: string;
  type: string;
  content: string;
  status: string;
  created_at: string;
}

export interface Agent {
  id: string;
  name?: string;
  role?: string;
  status: string;
  enabled: number;
  approval_status?: string;
  last_seen_at?: string;
  connector_version?: string;
  hub_urls?: string | string[];
}

export interface HubEvent {
  seq: number;
  task_id?: number | null;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Invite {
  id: string;
  status: string;
  claimed_by?: string;
  agent_kind?: string;
  name_hint?: string;
  expires_at?: string;
}

export interface MobileRelayPairing {
  pairing_id: string;
  status: "pending" | "claimed" | "confirmed" | "expired" | "failed";
  comparison_code?: string | null;
  mobile_device_id?: string | null;
  expires_at: string;
  qr?: Record<string, unknown>;
}

export interface MobileRelayDevice {
  device_id: string;
  display_name?: string;
  status: "pending" | "active" | "revoked";
  last_seen_at?: string | null;
  created_at: string;
  updated_at: string;
  revoked_at?: string | null;
}

export interface MobileRelayStatus {
  enabled: boolean;
  relay_url?: string | null;
  supervisor: {
    state: string;
    last_error_type?: string | null;
    last_success_at?: string | null;
  };
  devices: MobileRelayDevice[];
  pairing?: MobileRelayPairing | null;
}

async function ensureSession(force = false) {
  if (!force && session && session.expiresAt > Date.now() + 30_000) {
    return session;
  }
  const issued = await beginAdminSession();
  session = {
    ...issued,
    expiresAt: Date.now() + issued.session_expires_in * 1000,
  };
  return session;
}

export async function adminApi<T>(
  path: string,
  init: AdminRequestInit = {},
  retry = true,
): Promise<T> {
  const current = await ensureSession();
  const {
    idempotencyKey,
    requestId = createMutationId("request"),
    timeoutMs = 20_000,
    ...requestInit
  } = init;
  const method = String(requestInit.method || "GET").toUpperCase();
  const headers = new Headers(requestInit.headers);
  headers.set("Accept", "application/json");
  headers.set("Authorization", `Session ${current.session_token}`);
  headers.set("X-Request-ID", requestId);
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers.set("X-CSRF-Token", current.csrf_token);
    if (idempotencyKey) headers.set("Idempotency-Key", idempotencyKey);
    if (requestInit.body != null) headers.set("Content-Type", "application/json");
  }
  const controller = new AbortController();
  let timedOut = false;
  const externalSignal = requestInit.signal;
  const abortFromCaller = () => controller.abort(externalSignal?.reason);
  if (externalSignal?.aborted) abortFromCaller();
  else externalSignal?.addEventListener("abort", abortFromCaller, { once: true });
  const timeout = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, Math.max(1, timeoutMs));
  let response: Response;
  try {
    response = await fetch(`${HUB_URL}/admin/v1${path}`, {
      ...requestInit,
      method,
      headers,
      signal: controller.signal,
      cache: "no-store",
    });
  } catch (cause) {
    if (timedOut) throw new Error("Hub 请求超时，请重试");
    throw cause;
  } finally {
    window.clearTimeout(timeout);
    externalSignal?.removeEventListener("abort", abortFromCaller);
  }
  if (response.status === 401 && retry) {
    session = null;
    await ensureSession(true);
    return adminApi<T>(
      path,
      { ...init, idempotencyKey, requestId, timeoutMs },
      false,
    );
  }
  const payload = (await response.json().catch(() => ({
    ok: false,
    error: response.statusText,
  }))) as T & { ok?: boolean; error?: string | { message?: string } };
  if (!response.ok || payload.ok === false) {
    let message =
      typeof payload.error === "object"
        ? payload.error.message
        : payload.error;
    if (response.status === 429) {
      message = "操作过于频繁，请稍后再试";
    } else if (response.status >= 500) {
      message = "本地服务暂时无法处理请求，请稍后重试";
    }
    throw new Error(message || `Hub 请求失败（${response.status}）`);
  }
  return payload;
}

export const listTasks = async (archived = false) =>
  (
    await adminApi<{ tasks: Task[] }>(
      `/tasks${archived ? "?archived=1" : ""}`,
    )
  ).tasks;

export const createTask = (
  title: string,
  participants: string[],
  idempotencyKey = createMutationId("task.create"),
) =>
  adminApi<{ task_id: number }>("/tasks", {
    method: "POST",
    idempotencyKey,
    body: JSON.stringify({
      title,
      text: "",
      role: "general",
      priority: "normal",
      participants,
      auto_mode: "balanced",
      agent_policy: "team",
      proactive_enabled: true,
      message_limit: 40,
    }),
  });

export const archiveTask = (
  id: number,
  idempotencyKey = createMutationId("task.archive"),
) =>
  adminApi(`/tasks/${id}/archive`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const restoreTask = (
  id: number,
  idempotencyKey = createMutationId("task.restore"),
) =>
  adminApi(`/tasks/${id}/restore`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const deleteTask = (
  id: number,
  idempotencyKey = createMutationId("task.delete"),
) =>
  adminApi(`/tasks/${id}`, {
    method: "DELETE",
    idempotencyKey,
    body: "{}",
  });

export const listMessages = async (taskId: number, before?: string) =>
  adminApi<{ messages: ChatMessage[]; has_more?: boolean }>(
    `/chat/${taskId}/messages?limit=100${
      before ? `&before=${encodeURIComponent(before)}` : ""
    }`,
  );

export const sendMessage = (
  taskId: number,
  content: string,
  clientMessageId = createMutationId("message"),
) =>
  adminApi(`/chat/${taskId}/send`, {
    method: "POST",
    idempotencyKey: clientMessageId,
    body: JSON.stringify({
      sender: "user",
      content,
      client_message_id: clientMessageId,
    }),
  });

export const listAgents = async () =>
  (await adminApi<{ agents: Agent[] }>("/agents")).agents.filter(
    (agent) => agent.id !== "user",
  );

export const renameAgent = (
  id: string,
  name: string,
  idempotencyKey = createMutationId("agent.rename"),
) =>
  adminApi(`/agents/${encodeURIComponent(id)}/name`, {
    method: "PATCH",
    idempotencyKey,
    body: JSON.stringify({ name }),
  });

export const setAgentEnabled = (
  id: string,
  enabled: boolean,
  idempotencyKey = createMutationId("agent.enabled"),
) =>
  adminApi(`/agents/${encodeURIComponent(id)}/${enabled ? "resume" : "pause"}`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const pingAgent = (
  id: string,
  idempotencyKey = createMutationId("agent.ping"),
) =>
  adminApi(`/agents/${encodeURIComponent(id)}/ping`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const repairAgent = (
  id: string,
  idempotencyKey = createMutationId("agent.repair"),
) =>
  adminApi<{ message?: string }>(`/agents/${encodeURIComponent(id)}/repair`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const createPairingInvite = (
  id: string,
  idempotencyKey = createMutationId("agent.repair-invite"),
) =>
  adminApi<{
    invite: {
      invite_url?: string;
      install_command?: string;
      ai_instructions?: string;
    };
  }>(`/agents/${encodeURIComponent(id)}/pairing-invite`, {
    method: "POST",
    idempotencyKey,
    body: JSON.stringify({ ttl_seconds: 1800 }),
  });

export const removeAgent = (
  id: string,
  idempotencyKey = createMutationId("agent.delete"),
) =>
  adminApi(`/agents/${encodeURIComponent(id)}/delete`, {
    method: "DELETE",
    idempotencyKey,
    body: "{}",
  });

export const createInvite = (
  agentKind: "openclaw" | "codex" | "claude-code" | "hermes",
  name: string,
  idempotencyKey = createMutationId("invite.create"),
  connectionScope: "auto" | "local" = "auto",
) =>
  adminApi<{
    invite: {
      id: string;
      invite_url?: string;
      url?: string;
      install_command?: string;
      ai_instructions?: string;
      bootstrap?: { commands?: { windows_powershell?: string } };
    };
  }>("/invites", {
    method: "POST",
    idempotencyKey,
    body: JSON.stringify({
      platform: "auto",
      ...(connectionScope === "local" ? { connection_scope: "local" } : {}),
      mode: "client",
      agent_kind: agentKind,
      name_hint: name,
      role: "agent",
      target_room_id: null,
    }),
  });

export const listInvites = async () =>
  (await adminApi<{ invites: Invite[] }>("/invites")).invites;

export const actOnInvite = (
  id: string,
  action: "approve" | "reject",
  idempotencyKey = createMutationId(`invite.${action}`),
) =>
  adminApi(`/invites/${encodeURIComponent(id)}/${action}`, {
    method: "POST",
    idempotencyKey,
    body: "{}",
  });

export const listEvents = (afterSeq: number) =>
  adminApi<{ events: HubEvent[] }>(
    `/events?after_seq=${Math.max(0, afterSeq)}&limit=500`,
  );

export const getMobileRelayStatus = () =>
  adminApi<MobileRelayStatus & { ok: boolean }>("/mobile-relay/status");

export const createMobileRelayPairing = (
  displayName: string,
  idempotencyKey = createMutationId("mobile.pairing.create"),
) =>
  adminApi<{
    pairing_id: string;
    status: string;
    qr: Record<string, unknown>;
  }>("/mobile-relay/pairings", {
    method: "POST",
    idempotencyKey,
    body: JSON.stringify({ display_name: displayName }),
  });

export const refreshMobileRelayPairing = (pairingId: string) =>
  adminApi<{
    pairing_id: string;
    workspace_id: string;
    status: string;
    comparison_code?: string | null;
    mobile_device?: { device_id: string; display_name?: string } | null;
  }>(`/mobile-relay/pairings/${encodeURIComponent(pairingId)}`);

export const confirmMobileRelayPairing = (
  pairingId: string,
  comparisonCode: string,
  idempotencyKey = createMutationId("mobile.pairing.confirm"),
) =>
  adminApi(`/mobile-relay/pairings/${encodeURIComponent(pairingId)}/confirm`, {
    method: "POST",
    idempotencyKey,
    body: JSON.stringify({ comparison_code: comparisonCode }),
  });

export const revokeMobileRelayDevice = (
  deviceId: string,
  idempotencyKey = createMutationId("mobile.device.revoke"),
) =>
  adminApi(`/mobile-relay/devices/${encodeURIComponent(deviceId)}`, {
    method: "DELETE",
    idempotencyKey,
    body: "{}",
  });
