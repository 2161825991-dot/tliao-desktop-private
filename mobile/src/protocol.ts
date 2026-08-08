import { z } from "zod";

const uuidSchema = z.string().uuid();
const dateTimeSchema = z.string().datetime({ offset: true });
const base64Schema = z
  .string()
  .regex(/^[A-Za-z0-9+/]*={0,2}$/, "必须是Base64字符串");

export const relayEnvelopeSchema = z
  .object({
    version: z.literal(1),
    envelope_id: uuidSchema,
    workspace_id: z.string().min(1).max(128),
    sender_device_id: z.string().min(1).max(128),
    recipient_device_id: z.string().min(1).max(128),
    device_counter: z.number().int().min(1),
    kind: z.enum(["command", "event", "snapshot"]),
    key_id: z.string().min(1).max(128),
    nonce: base64Schema.min(16).max(128),
    ciphertext: base64Schema.min(1).max(2_097_152),
    signature: base64Schema.min(32).max(512),
    created_at: dateTimeSchema,
    expires_at: dateTimeSchema,
    relay_seq: z.number().int().min(1).optional(),
  })
  .strict();

export type RelayEnvelope = z.infer<typeof relayEnvelopeSchema>;

export const apiErrorSchema = z
  .object({
    ok: z.literal(false),
    error: z
      .object({
        code: z.string().regex(/^[a-z][a-z0-9_]{2,63}$/),
        message: z.string().min(1).max(500),
      })
      .strict(),
    request_id: z.string().min(1).max(128),
  })
  .strict();

export type ApiErrorEnvelope = z.infer<typeof apiErrorSchema>;

export const pairingQrSchema = z
  .object({
    version: z.literal(1),
    relay_url: z.string().url(),
    pairing_id: z.string().min(1).max(128),
    hub_public_key: base64Schema.min(32).max(256),
    hub_signing_public_key: base64Schema.min(32).max(256),
    nonce: base64Schema.min(16).max(128),
    expires_at: dateTimeSchema,
    hub_signature: base64Schema.min(32).max(512),
  })
  .strict();

export type PairingQrPayload = z.infer<typeof pairingQrSchema>;

function decodeQrText(value: string) {
  const trimmed = value.trim();
  if (trimmed.startsWith("tliao://pair?payload=")) {
    const url = new URL(trimmed);
    const payload = url.searchParams.get("payload");
    if (!payload) throw new Error("二维码缺少配对内容");
    return payload;
  }
  return trimmed;
}

export function parsePairingQr(value: string, now = Date.now()) {
  let decoded: unknown;
  try {
    decoded = JSON.parse(decodeQrText(value));
  } catch {
    throw new Error("无法识别配对二维码");
  }
  const payload = pairingQrSchema.parse(decoded);
  const relay = new URL(payload.relay_url);
  const isLocal =
    relay.hostname === "127.0.0.1" || relay.hostname === "localhost";
  if (relay.protocol !== "https:" && !(isLocal && relay.protocol === "http:")) {
    throw new Error("配对服务器必须使用HTTPS");
  }
  if (Date.parse(payload.expires_at) <= now) {
    throw new Error("配对二维码已过期，请在电脑上重新生成");
  }
  return payload;
}
