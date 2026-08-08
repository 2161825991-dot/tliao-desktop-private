function fallbackUuid() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (token) => {
    const value = Math.floor(Math.random() * 16);
    const nibble = token === "x" ? value : (value & 0x3) | 0x8;
    return nibble.toString(16);
  });
}

export function createMutationId(prefix = "mobile") {
  const random =
    globalThis.crypto?.randomUUID?.() || fallbackUuid();
  return `${prefix}.${random}`;
}
