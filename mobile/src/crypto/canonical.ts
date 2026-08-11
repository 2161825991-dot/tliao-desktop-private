const ENVELOPE_AAD_FIELDS = [
  "version",
  "envelope_id",
  "workspace_id",
  "sender_device_id",
  "recipient_device_id",
  "device_counter",
  "kind",
  "key_id",
  "created_at",
  "expires_at",
] as const;

type JsonPrimitive = null | boolean | number | string;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };

function normalize(value: JsonValue): JsonValue {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, normalize(value[key] as JsonValue)]),
    );
  }
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new Error("协议JSON不允许NaN或Infinity");
  }
  return value;
}

export function canonicalJson(value: JsonValue): string {
  return JSON.stringify(normalize(value));
}

export function envelopeAad(
  envelope: Record<string, JsonValue>,
): string {
  const selected: Record<string, JsonValue> = {};
  for (const field of ENVELOPE_AAD_FIELDS) {
    if (!(field in envelope)) throw new Error(`加密信封缺少字段: ${field}`);
    selected[field] = envelope[field] as JsonValue;
  }
  return canonicalJson(selected);
}
