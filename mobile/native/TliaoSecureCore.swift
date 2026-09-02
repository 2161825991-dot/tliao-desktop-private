import Clibsodium
import CryptoKit
import ExpoModulesCore
import Foundation
import Security

private let stateVersion = 2
private let legacyStateVersion = 1
private let pairwiseKeyId = "pairwise-v1"
private let maxSafeCounter: Int64 = 9_007_199_254_740_991

private func canonicalWireTimestamp(_ value: String) throws -> String {
  let fractional = ISO8601DateFormatter()
  fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
  let seconds = ISO8601DateFormatter()
  seconds.formatOptions = [.withInternetDateTime]
  guard let date = fractional.date(from: value) ?? seconds.date(from: value) else {
    throw SecureCoreFailure.invalid("信封时间格式无效")
  }
  return seconds.string(from: date)
}

private struct StoredEnvelope: Codable {
  let operationId: String
  let version: Int
  let envelopeId: String
  let workspaceId: String
  let senderDeviceId: String
  let recipientDeviceId: String
  let deviceCounter: Int64
  let kind: String
  let keyId: String
  let nonce: String
  let ciphertext: String
  let signature: String
  let createdAt: String
  let expiresAt: String

  func bridgeValue() -> [String: Any] {
    [
      "version": version,
      "envelope_id": envelopeId,
      "workspace_id": workspaceId,
      "sender_device_id": senderDeviceId,
      "recipient_device_id": recipientDeviceId,
      "device_counter": deviceCounter,
      "kind": kind,
      "key_id": keyId,
      "nonce": nonce,
      "ciphertext": ciphertext,
      "signature": signature,
      "created_at": createdAt,
      "expires_at": expiresAt,
    ]
  }
}
private struct IdentityState: Codable {
  let deviceId: String
  let signingPublicKey: String
  let signingSecretKey: String
  let encryptionPublicKey: String
  let encryptionSecretKey: String
}

private struct WorkspaceState: Codable {
  let workspaceId: String
  let hubDeviceId: String
  let mobileDeviceId: String
  let keyId: String
  let contentKey: String
  let peerSigningPublicKey: String
  var nextCounter: Int64
  var acceptedCounters: [String: Int64]
  var envelopes: [String: StoredEnvelope]
}

private struct SecureState: Codable {
  var version = stateVersion
  var identity: IdentityState?
  var workspaces: [String: WorkspaceState] = [:]
}

private enum SecureCoreFailure: Error, LocalizedError {
  case invalid(String)
  case crypto(String)
  case storage(String)

  var errorDescription: String? {
    switch self {
    case .invalid(let message), .crypto(let message), .storage(let message):
      return message
    }
  }
}

private final class KeychainStateStore {
  private let service =
    (Bundle.main.bundleIdentifier ?? "com.tliao.mobile") + ".securecore"
  private let account = "state-v1"
  private let encoder = JSONEncoder()
  private let decoder = JSONDecoder()

  func load() throws -> SecureState {
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
      kSecReturnData as String: true,
      kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecItemNotFound { return SecureState() }
    guard status == errSecSuccess, let data = result as? Data else {
      throw SecureCoreFailure.storage("无法读取系统钥匙串（\(status)）")
    }
    do {
      var state = try decoder.decode(SecureState.self, from: data)
      guard (legacyStateVersion...stateVersion).contains(state.version) else {
        throw SecureCoreFailure.storage("手机安全状态版本不受支持")
      }
      if state.version == legacyStateVersion {
        state.version = stateVersion
        // v1 advanced replay protection before the decrypted projection was
        // durable. Drop only those legacy inbound counters so an interrupted
        // first sync can safely retry after upgrading to v2.
        for workspaceId in Array(state.workspaces.keys) {
          guard var workspace = state.workspaces[workspaceId] else { continue }
          workspace.acceptedCounters = [:]
          state.workspaces[workspaceId] = workspace
        }
      }
      return state
    } catch let error as SecureCoreFailure {
      throw error
    } catch {
      throw SecureCoreFailure.storage("手机安全状态已损坏")
    }
  }

  func save(_ state: SecureState) throws {
    let data: Data
    do {
      data = try encoder.encode(state)
    } catch {
      throw SecureCoreFailure.storage("无法编码手机安全状态")
    }
    let base: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
    ]
    let update: [String: Any] = [
      kSecValueData as String: data,
      kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
    ]
    let status = SecItemUpdate(base as CFDictionary, update as CFDictionary)
    if status == errSecItemNotFound {
      var insert = base
      update.forEach { insert[$0.key] = $0.value }
      let insertStatus = SecItemAdd(insert as CFDictionary, nil)
      guard insertStatus == errSecSuccess else {
        throw SecureCoreFailure.storage("无法写入系统钥匙串（\(insertStatus)）")
      }
      return
    }
    guard status == errSecSuccess else {
      throw SecureCoreFailure.storage("无法更新系统钥匙串（\(status)）")
    }
  }
}

private final class SecureCore {
  private let lock = NSLock()
  private let store = KeychainStateStore()

  init() {
    guard sodium_init() >= 0 else { return }
  }

  private func synchronized<T>(_ work: () throws -> T) throws -> T {
    lock.lock()
    defer { lock.unlock() }
    return try work()
  }

  private func strictBase64(_ value: String, bytes: Int, name: String) throws -> [UInt8] {
    guard let data = Data(base64Encoded: value, options: []), data.count == bytes else {
      throw SecureCoreFailure.invalid("\(name)格式无效")
    }
    return [UInt8](data)
  }

  private func publicIdentity(_ identity: IdentityState) -> [String: Any] {
    [
      "deviceId": identity.deviceId,
      "keyId": "identity-v1",
      "signingPublicKey": identity.signingPublicKey,
      "encryptionPublicKey": identity.encryptionPublicKey,
    ]
  }

  func ensureIdentity() throws -> [String: Any] {
    try synchronized {
      var state = try store.load()
      if let identity = state.identity { return publicIdentity(identity) }
      var signingPublic = [UInt8](repeating: 0, count: 32)
      var signingSecret = [UInt8](repeating: 0, count: 64)
      guard crypto_sign_keypair(&signingPublic, &signingSecret) == 0 else {
        throw SecureCoreFailure.crypto("无法生成Ed25519设备身份")
      }
      var encryptionSecret = [UInt8](repeating: 0, count: 32)
      randombytes_buf(&encryptionSecret, encryptionSecret.count)
      var encryptionPublic = [UInt8](repeating: 0, count: 32)
      guard crypto_scalarmult_base(&encryptionPublic, encryptionSecret) == 0 else {
        throw SecureCoreFailure.crypto("无法生成X25519设备身份")
      }
      let identity = IdentityState(
        deviceId: UUID().uuidString.lowercased(),
        signingPublicKey: Data(signingPublic).base64EncodedString(),
        signingSecretKey: Data(signingSecret).base64EncodedString(),
        encryptionPublicKey: Data(encryptionPublic).base64EncodedString(),
        encryptionSecretKey: Data(encryptionSecret).base64EncodedString()
      )
      state.identity = identity
      try store.save(state)
      return publicIdentity(identity)
    }
  }

  func publicIdentityIfPresent() throws -> [String: Any]? {
    try synchronized { try store.load().identity.map(publicIdentity) }
  }

  private func sign(_ bytes: [UInt8], identity: IdentityState) throws -> String {
    let secret = try strictBase64(
      identity.signingSecretKey,
      bytes: 64,
      name: "设备签名私钥"
    )
    var signature = [UInt8](repeating: 0, count: 64)
    guard crypto_sign_detached(&signature, nil, bytes, UInt64(bytes.count), secret) == 0 else {
      throw SecureCoreFailure.crypto("设备签名失败")
    }
    return Data(signature).base64EncodedString()
  }

  func signRequest(_ input: [String: Any]) throws -> String {
    try synchronized {
      let state = try store.load()
      guard let identity = state.identity else {
        throw SecureCoreFailure.storage("手机设备身份尚未创建")
      }
      let method = try requiredString(input, "method").uppercased()
      let path = try requiredString(input, "path")
      let requestId = try requiredString(input, "requestId")
      let idempotencyKey = try requiredString(input, "idempotencyKey")
      let counter = try requiredCounter(input, "deviceCounter")
      let digest = try requiredString(input, "bodySha256").lowercased()
      guard digest.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil else {
        throw SecureCoreFailure.invalid("请求正文摘要无效")
      }
      let message = [method, path, requestId, idempotencyKey, String(counter), digest]
        .joined(separator: "\n")
      return try sign([UInt8](message.utf8), identity: identity)
    }
  }

  func signWebSocketChallenge(_ challenge: String, deviceId: String) throws -> String {
    try synchronized {
      let state = try store.load()
      guard let identity = state.identity, identity.deviceId == deviceId else {
        throw SecureCoreFailure.invalid("WebSocket设备身份不匹配")
      }
      let message = "tliao-ws-v1\n\(challenge)\n\(deviceId)"
      return try sign([UInt8](message.utf8), identity: identity)
    }
  }

  func derivePairingKey(_ input: [String: Any]) throws -> [String: Any] {
    try synchronized {
      var state = try store.load()
      guard let identity = state.identity else {
        throw SecureCoreFailure.storage("手机设备身份尚未创建")
      }
      let workspaceId = try requiredString(input, "workspaceId")
      let hubDeviceId = try requiredString(input, "hubDeviceId")
      let mobileDeviceId = try requiredString(input, "mobileDeviceId")
      guard mobileDeviceId == identity.deviceId else {
        throw SecureCoreFailure.invalid("配对手机身份不匹配")
      }
      let localSecret = try strictBase64(
        identity.encryptionSecretKey,
        bytes: 32,
        name: "设备协商私钥"
      )
      let peerPublic = try strictBase64(
        requiredString(input, "peerEncryptionPublicKey"),
        bytes: 32,
        name: "电脑协商公钥"
      )
      let peerSigning = try strictBase64(
        requiredString(input, "peerSigningPublicKey"),
        bytes: 32,
        name: "电脑签名公钥"
      )
      var shared = [UInt8](repeating: 0, count: 32)
      guard crypto_scalarmult(&shared, localSecret, peerPublic) == 0 else {
        throw SecureCoreFailure.crypto("无法与电脑建立安全密钥")
      }
      let saltInput = Data("tliao-relay-v1\0\(workspaceId)".utf8)
      let salt = Data(SHA256.hash(data: saltInput))
      let info = Data(
        "pairwise-content-key\0\(workspaceId)\0\(hubDeviceId)\0\(mobileDeviceId)".utf8
      )
      let derived = HKDF<SHA256>.deriveKey(
        inputKeyMaterial: SymmetricKey(data: Data(shared)),
        salt: salt,
        info: info,
        outputByteCount: 32
      )
      let contentKey = derived.withUnsafeBytes { Data($0).base64EncodedString() }
      let previous = state.workspaces[workspaceId]
      state.workspaces[workspaceId] = WorkspaceState(
        workspaceId: workspaceId,
        hubDeviceId: hubDeviceId,
        mobileDeviceId: mobileDeviceId,
        keyId: pairwiseKeyId,
        contentKey: contentKey,
        peerSigningPublicKey: Data(peerSigning).base64EncodedString(),
        nextCounter: previous?.nextCounter ?? 1,
        acceptedCounters: previous?.acceptedCounters ?? [:],
        envelopes: previous?.envelopes ?? [:]
      )
      try store.save(state)
      return ["keyId": pairwiseKeyId]
    }
  }

  func sealEnvelope(_ input: [String: Any]) throws -> [String: Any] {
    try synchronized {
      var state = try store.load()
      guard let identity = state.identity else {
        throw SecureCoreFailure.storage("手机设备身份尚未创建")
      }
      let operationId = try requiredString(input, "operationId")
      let workspaceId = try requiredString(input, "workspaceId")
      guard var workspace = state.workspaces[workspaceId] else {
        throw SecureCoreFailure.storage("此工作区尚未完成安全配对")
      }
      if let cached = workspace.envelopes[operationId] {
        return cached.bridgeValue()
      }
      let envelopeId = try requiredString(input, "envelopeId")
      guard UUID(uuidString: envelopeId) != nil else {
        throw SecureCoreFailure.invalid("信封编号无效")
      }
      let sender = try requiredString(input, "senderDeviceId")
      let recipient = try requiredString(input, "recipientDeviceId")
      let kind = try requiredString(input, "kind")
      let keyId = try requiredString(input, "keyId")
      guard sender == identity.deviceId,
            sender == workspace.mobileDeviceId,
            recipient == workspace.hubDeviceId,
            kind == "command",
            keyId == workspace.keyId
      else {
        throw SecureCoreFailure.invalid("信封路由或密钥不匹配")
      }
      guard workspace.nextCounter > 0, workspace.nextCounter <= maxSafeCounter else {
        throw SecureCoreFailure.storage("设备计数器已超出安全范围")
      }
      let createdAt = try canonicalWireTimestamp(requiredString(input, "createdAt"))
      let expiresAt = try canonicalWireTimestamp(requiredString(input, "expiresAt"))
      let plaintext = try canonicalJSONData(requiredString(input, "plaintextJson"))
      let counter = workspace.nextCounter
      let aadObject: [String: Any] = [
        "version": 1,
        "envelope_id": envelopeId,
        "workspace_id": workspaceId,
        "sender_device_id": sender,
        "recipient_device_id": recipient,
        "device_counter": counter,
        "kind": kind,
        "key_id": keyId,
        "created_at": createdAt,
        "expires_at": expiresAt,
      ]
      let aad = try canonicalJSONData(aadObject)
      let key = try strictBase64(workspace.contentKey, bytes: 32, name: "配对内容密钥")
      var nonce = [UInt8](repeating: 0, count: 24)
      randombytes_buf(&nonce, nonce.count)
      var ciphertext = [UInt8](repeating: 0, count: plaintext.count + 16)
      var ciphertextLength: UInt64 = 0
      let encryptionResult = plaintext.withUnsafeBytes { messageBuffer in
        aad.withUnsafeBytes { aadBuffer in
          crypto_aead_xchacha20poly1305_ietf_encrypt(
            &ciphertext,
            &ciphertextLength,
            messageBuffer.bindMemory(to: UInt8.self).baseAddress,
            UInt64(plaintext.count),
            aadBuffer.bindMemory(to: UInt8.self).baseAddress,
            UInt64(aad.count),
            nil,
            nonce,
            key
          )
        }
      }
      guard encryptionResult == 0 else {
        throw SecureCoreFailure.crypto("聊天内容加密失败")
      }
      ciphertext.removeSubrange(Int(ciphertextLength)..<ciphertext.count)
      let nonce64 = Data(nonce).base64EncodedString()
      let ciphertext64 = Data(ciphertext).base64EncodedString()
      var signable = aadObject
      signable["nonce"] = nonce64
      signable["ciphertext"] = ciphertext64
      let signature = try sign([UInt8](canonicalJSONData(signable)), identity: identity)
      let stored = StoredEnvelope(
        operationId: operationId,
        version: 1,
        envelopeId: envelopeId,
        workspaceId: workspaceId,
        senderDeviceId: sender,
        recipientDeviceId: recipient,
        deviceCounter: counter,
        kind: kind,
        keyId: keyId,
        nonce: nonce64,
        ciphertext: ciphertext64,
        signature: signature,
        createdAt: createdAt,
        expiresAt: expiresAt
      )
      workspace.nextCounter += 1
      workspace.envelopes[operationId] = stored
      pruneEnvelopes(&workspace.envelopes)
      state.workspaces[workspaceId] = workspace
      try store.save(state)
      return stored.bridgeValue()
    }
  }

  func openEnvelope(_ envelope: [String: Any]) throws -> [String: Any] {
    try synchronized {
      let state = try store.load()
      let workspaceId = try requiredString(envelope, "workspace_id")
      guard let workspace = state.workspaces[workspaceId] else {
        throw SecureCoreFailure.storage("此工作区尚未完成安全配对")
      }
      let sender = try requiredString(envelope, "sender_device_id")
      let recipient = try requiredString(envelope, "recipient_device_id")
      let counter = try requiredCounter(envelope, "device_counter")
      guard sender == workspace.hubDeviceId,
            recipient == workspace.mobileDeviceId,
            try requiredString(envelope, "key_id") == workspace.keyId,
            ["event", "snapshot"].contains(try requiredString(envelope, "kind"))
      else {
        throw SecureCoreFailure.invalid("收到的信封不属于此手机")
      }
      let previousCounter = workspace.acceptedCounters[sender] ?? 0
      guard counter > previousCounter else {
        throw SecureCoreFailure.invalid("已拒绝重复或乱序的加密信封")
      }
      let aadFields = [
        "version", "envelope_id", "workspace_id", "sender_device_id",
        "recipient_device_id", "device_counter", "kind", "key_id",
        "created_at", "expires_at",
      ]
      var aadObject: [String: Any] = [:]
      for field in aadFields {
        guard let value = envelope[field] else {
          throw SecureCoreFailure.invalid("加密信封缺少字段：\(field)")
        }
        aadObject[field] = value
      }
      var signable = aadObject
      signable["nonce"] = try requiredString(envelope, "nonce")
      signable["ciphertext"] = try requiredString(envelope, "ciphertext")
      let signature = try strictBase64(
        requiredString(envelope, "signature"),
        bytes: 64,
        name: "信封签名"
      )
      let peerSigning = try strictBase64(
        workspace.peerSigningPublicKey,
        bytes: 32,
        name: "电脑签名公钥"
      )
      let signingBytes = [UInt8](try canonicalJSONData(signable))
      guard crypto_sign_verify_detached(
        signature,
        signingBytes,
        UInt64(signingBytes.count),
        peerSigning
      ) == 0 else {
        throw SecureCoreFailure.crypto("电脑事件签名验证失败")
      }
      let nonce = try strictBase64(
        requiredString(envelope, "nonce"),
        bytes: 24,
        name: "信封nonce"
      )
      guard let ciphertextData = Data(
        base64Encoded: try requiredString(envelope, "ciphertext"),
        options: []
      ), ciphertextData.count >= 16 else {
        throw SecureCoreFailure.invalid("信封密文格式无效")
      }
      let ciphertext = [UInt8](ciphertextData)
      let aad = try canonicalJSONData(aadObject)
      let key = try strictBase64(workspace.contentKey, bytes: 32, name: "配对内容密钥")
      var plaintext = [UInt8](repeating: 0, count: ciphertext.count - 16)
      var plaintextLength: UInt64 = 0
      let decryptionResult = aad.withUnsafeBytes { aadBuffer in
        crypto_aead_xchacha20poly1305_ietf_decrypt(
          &plaintext,
          &plaintextLength,
          nil,
          ciphertext,
          UInt64(ciphertext.count),
          aadBuffer.bindMemory(to: UInt8.self).baseAddress,
          UInt64(aad.count),
          nonce,
          key
        )
      }
      guard decryptionResult == 0 else {
        throw SecureCoreFailure.crypto("信封密文校验失败")
      }
      plaintext.removeSubrange(Int(plaintextLength)..<plaintext.count)
      guard let plaintextJSON = String(bytes: plaintext, encoding: .utf8) else {
        throw SecureCoreFailure.crypto("解密内容不是UTF-8")
      }
      _ = try canonicalJSONData(plaintextJSON)
      return [
        "plaintextJson": plaintextJSON,
        "senderDeviceId": sender,
        "deviceCounter": counter,
      ]
    }
  }

  func commitOpenedEnvelope(_ input: [String: Any]) throws {
    try synchronized {
      var state = try store.load()
      let workspaceId = try requiredString(input, "workspaceId")
      guard var workspace = state.workspaces[workspaceId] else {
        throw SecureCoreFailure.storage("此工作区尚未完成安全配对")
      }
      let sender = try requiredString(input, "senderDeviceId")
      let counter = try requiredCounter(input, "deviceCounter")
      guard sender == workspace.hubDeviceId else {
        throw SecureCoreFailure.invalid("信封发送方与工作区不匹配")
      }
      let previous = workspace.acceptedCounters[sender] ?? 0
      guard counter >= previous else {
        throw SecureCoreFailure.invalid("不能回退已提交的信封计数器")
      }
      if counter == previous { return }
      workspace.acceptedCounters[sender] = counter
      state.workspaces[workspaceId] = workspace
      try store.save(state)
    }
  }

  func deleteWorkspaceKeys(_ workspaceId: String) throws {
    try synchronized {
      var state = try store.load()
      state.workspaces.removeValue(forKey: workspaceId)
      try store.save(state)
    }
  }

  private func requiredString(_ input: [String: Any], _ key: String) throws -> String {
    guard let value = input[key] as? String, !value.isEmpty else {
      throw SecureCoreFailure.invalid("缺少参数：\(key)")
    }
    return value
  }

  private func requiredCounter(_ input: [String: Any], _ key: String) throws -> Int64 {
    let value: Int64?
    if let number = input[key] as? NSNumber { value = number.int64Value }
    else if let integer = input[key] as? Int64 { value = integer }
    else if let integer = input[key] as? Int { value = Int64(integer) }
    else { value = nil }
    guard let counter = value, counter > 0, counter <= maxSafeCounter else {
      throw SecureCoreFailure.invalid("设备计数器无效")
    }
    return counter
  }

  private func canonicalJSONData(_ json: String) throws -> Data {
    guard let data = json.data(using: .utf8) else {
      throw SecureCoreFailure.invalid("JSON不是UTF-8")
    }
    let value = try JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed])
    return try canonicalJSONData(value)
  }

  private func canonicalJSONData(_ value: Any) throws -> Data {
    guard JSONSerialization.isValidJSONObject(value) else {
      throw SecureCoreFailure.invalid("协议JSON无效")
    }
    return try JSONSerialization.data(
      withJSONObject: value,
      options: [.sortedKeys, .withoutEscapingSlashes]
    )
  }

  private func pruneEnvelopes(_ envelopes: inout [String: StoredEnvelope]) {
    if envelopes.count <= 1024 { return }
    let removeCount = envelopes.count - 1024
    let expiredFirst = envelopes.values.sorted {
      if $0.expiresAt == $1.expiresAt { return $0.operationId < $1.operationId }
      return $0.expiresAt < $1.expiresAt
    }
    for envelope in expiredFirst.prefix(removeCount) {
      envelopes.removeValue(forKey: envelope.operationId)
    }
  }
}

public final class TliaoSecureCore: Module {
  private let core = SecureCore()

  public func definition() -> ModuleDefinition {
    Name("TliaoSecureCore")

    AsyncFunction("ensureDeviceIdentity") { () throws -> [String: Any] in
      try self.core.ensureIdentity()
    }
    AsyncFunction("getPublicIdentity") { () throws -> [String: Any]? in
      try self.core.publicIdentityIfPresent()
    }
    AsyncFunction("signRequest") { (input: [String: Any]) throws -> String in
      try self.core.signRequest(input)
    }
    AsyncFunction("signWebSocketChallenge") {
      (challenge: String, deviceId: String) throws -> String in
      try self.core.signWebSocketChallenge(challenge, deviceId: deviceId)
    }
    AsyncFunction("derivePairingKey") { (input: [String: Any]) throws -> [String: Any] in
      try self.core.derivePairingKey(input)
    }
    AsyncFunction("sealEnvelope") { (input: [String: Any]) throws -> [String: Any] in
      try self.core.sealEnvelope(input)
    }
    AsyncFunction("openEnvelope") { (envelope: [String: Any]) throws -> [String: Any] in
      try self.core.openEnvelope(envelope)
    }
    AsyncFunction("commitOpenedEnvelope") { (input: [String: Any]) throws in
      try self.core.commitOpenedEnvelope(input)
    }
    AsyncFunction("deleteWorkspaceKeys") { (workspaceId: String) throws in
      try self.core.deleteWorkspaceKeys(workspaceId)
    }
  }
}
