import * as Crypto from "expo-crypto";

export function createMutationId(prefix = "mobile") {
  return `${prefix}.${Crypto.randomUUID()}`;
}
