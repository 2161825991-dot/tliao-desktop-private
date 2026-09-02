import { requireOptionalNativeModule } from "expo";
import type { RelayEnvelope } from "@/protocol";

export interface PublicDeviceIdentity {
  deviceId: string;
  keyId: string;
  signingPublicKey: string;
  encryptionPublicKey: string;
}

export interface RequestSignatureInput {
  method: string;
  path: string;
  requestId: string;
  idempotencyKey: string;
  deviceCounter: number;
  bodySha256: string;
}

export interface PairingKeyInput {
  workspaceId: string;
  hubDeviceId: string;
  mobileDeviceId: string;
  peerEncryptionPublicKey: string;
  peerSigningPublicKey: string;
}

export interface SealEnvelopeInput {
  operationId: string;
  envelopeId: string;
  workspaceId: string;
  senderDeviceId: string;
  recipientDeviceId: string;
  kind: "command" | "event" | "snapshot";
  keyId: string;
  plaintextJson: string;
  createdAt: string;
  expiresAt: string;
}

export interface OpenEnvelopeResult {
  plaintextJson: string;
  senderDeviceId: string;
  deviceCounter: number;
}

export interface CommitOpenedEnvelopeInput {
  workspaceId: string;
  senderDeviceId: string;
  deviceCounter: number;
}

interface TliaoSecureCoreNative {
  ensureDeviceIdentity(): Promise<PublicDeviceIdentity>;
  getPublicIdentity(): Promise<PublicDeviceIdentity | null>;
  signRequest(input: RequestSignatureInput): Promise<string>;
  signWebSocketChallenge(challenge: string, deviceId: string): Promise<string>;
  verifyDetachedSignature(
    message: string,
    signature: string,
    publicKey: string,
  ): Promise<boolean>;
  derivePairingKey(input: PairingKeyInput): Promise<{ keyId: string }>;
  sealEnvelope(input: SealEnvelopeInput): Promise<RelayEnvelope>;
  openEnvelope(envelope: RelayEnvelope): Promise<OpenEnvelopeResult>;
  commitOpenedEnvelope(input: CommitOpenedEnvelopeInput): Promise<void>;
  deleteWorkspaceKeys(workspaceId: string): Promise<void>;
}

export class SecureCoreUnavailableError extends Error {
  readonly code = "native_crypto_required";

  constructor() {
    super("当前安装包缺少原生安全模块，已阻止处理聊天明文");
    this.name = "SecureCoreUnavailableError";
  }
}

let injectedForTests: TliaoSecureCoreNative | null | undefined;

function nativeModule(): TliaoSecureCoreNative | null {
  if (injectedForTests !== undefined) return injectedForTests;
  return requireOptionalNativeModule<TliaoSecureCoreNative>("TliaoSecureCore");
}

function requiredModule(): TliaoSecureCoreNative {
  const module = nativeModule();
  if (!module) throw new SecureCoreUnavailableError();
  return module;
}

export const secureCore = {
  isAvailable: () => nativeModule() !== null,
  ensureDeviceIdentity: () => requiredModule().ensureDeviceIdentity(),
  getPublicIdentity: () => requiredModule().getPublicIdentity(),
  signRequest: (input: RequestSignatureInput) =>
    requiredModule().signRequest(input),
  signWebSocketChallenge: (challenge: string, deviceId: string) =>
    requiredModule().signWebSocketChallenge(challenge, deviceId),
  verifyDetachedSignature: (
    message: string,
    signature: string,
    publicKey: string,
  ) => requiredModule().verifyDetachedSignature(message, signature, publicKey),
  derivePairingKey: (input: PairingKeyInput) =>
    requiredModule().derivePairingKey(input),
  sealEnvelope: (input: SealEnvelopeInput) =>
    requiredModule().sealEnvelope(input),
  openEnvelope: (envelope: RelayEnvelope) =>
    requiredModule().openEnvelope(envelope),
  commitOpenedEnvelope: (input: CommitOpenedEnvelopeInput) =>
    requiredModule().commitOpenedEnvelope(input),
  deleteWorkspaceKeys: (workspaceId: string) =>
    requiredModule().deleteWorkspaceKeys(workspaceId),
};

export function setSecureCoreForTests(
  module: TliaoSecureCoreNative | null | undefined,
) {
  const nodeEnv = (
    globalThis as typeof globalThis & {
      process?: { env?: { NODE_ENV?: string } };
    }
  ).process?.env?.NODE_ENV;
  if (nodeEnv !== "test") {
    throw new Error("安全模块替换只允许在测试环境使用");
  }
  injectedForTests = module;
}
