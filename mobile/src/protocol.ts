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

export const routedRelayEnvelopeSchema = z
  .object({
    route_type: z.string().min(1).max(64),
    route_key: z.string().min(1).max(256).nullable(),
    status: z.enum(["queued", "delivered", "expired"]),
    envelope: relayEnvelopeSchema,
  })
  .strict();

export type RoutedRelayEnvelope = z.infer<typeof routedRelayEnvelopeSchema>;

export const eventPageSchema = z
  .object({
    events: z.array(routedRelayEnvelopeSchema),
    next_seq: z.number().int().min(0),
    latest_seq: z.number().int().min(0),
  })
  .strict();

export const bootstrapResponseSchema = z
  .object({
    workspace_id: z.string().min(1).max(128),
    latest_seq: z.number().int().min(0),
    snapshot: routedRelayEnvelopeSchema.nullable(),
    hub_device: z
      .object({
        device_id: z.string().min(1).max(128),
        signing_public_key: base64Schema.min(40).max(128),
        encryption_public_key: base64Schema.min(40).max(128),
      })
      .strict()
      .nullable(),
  })
  .strict();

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

export const pairingClaimResultSchema = z
  .object({
    ok: z.literal(true),
    pairing_id: z.string().min(1).max(128),
    comparison_code: z.string().regex(/^\d{6}$/),
    status: z.enum(["pending_confirmation", "active"]),
    workspace_id: z.string().min(1).max(128),
    hub_device_id: z.string().min(1).max(128),
  })
  .strict();

const operationIdSchema = z
  .string()
  .min(8)
  .max(160)
  .regex(/^[A-Za-z0-9._:-]+$/);
const securePayloadBase = {
  version: z.literal(1),
  operation_id: operationIdSchema,
  sent_at: dateTimeSchema,
};
const roomTargetSchema = z.object({ room_id: z.string().min(1).max(128) }).strict();
const agentTargetSchema = z
  .object({ agent_id: z.string().min(1).max(128) })
  .strict();

export const mobileCommandSchema = z.discriminatedUnion("type", [
  z
    .object({
      ...securePayloadBase,
      type: z.literal("room.create"),
      payload: z
        .object({
          title: z.string().min(1).max(200),
          agent_ids: z.array(z.string().min(1).max(128)).max(32),
        })
        .strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("message.send"),
      payload: z
        .object({
          room_id: z.string().min(1).max(128),
          content: z.string().min(1).max(200_000),
          client_message_id: operationIdSchema,
        })
        .strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("room.archive"),
      payload: roomTargetSchema,
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("room.restore"),
      payload: roomTargetSchema,
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("agent.pause"),
      payload: agentTargetSchema,
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("agent.resume"),
      payload: agentTargetSchema,
    })
    .strict(),
]);

export type MobileCommand = z.infer<typeof mobileCommandSchema>;

const entityRecordSchema = z.record(z.string(), z.unknown());
const commandResultSchema = z
  .object({
    command_operation_id: operationIdSchema,
    status: z.enum(["succeeded", "failed"]),
    result: entityRecordSchema.optional(),
    error: z
      .object({
        code: z.string().min(3).max(64),
        message: z.string().min(1).max(500),
      })
      .strict()
      .optional(),
  })
  .strict();

export const hubEventSchema = z.discriminatedUnion("type", [
  z
    .object({
      ...securePayloadBase,
      type: z.literal("snapshot"),
      payload: z
        .object({
          latest_local_seq: z.number().int().min(0),
          rooms: z.array(entityRecordSchema),
          agents: z.array(entityRecordSchema),
          messages: z.array(entityRecordSchema),
        })
        .strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("room.upsert"),
      payload: z.object({ room: entityRecordSchema }).strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("message.upsert"),
      payload: z.object({ message: entityRecordSchema }).strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("agent.upsert"),
      payload: z.object({ agent: entityRecordSchema }).strict(),
    })
    .strict(),
  z
    .object({
      ...securePayloadBase,
      type: z.literal("command.result"),
      payload: commandResultSchema,
    })
    .strict(),
]);

export type HubEvent = z.infer<typeof hubEventSchema>;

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
