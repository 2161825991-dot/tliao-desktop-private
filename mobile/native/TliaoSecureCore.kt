package com.tliao.mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.goterl.lazysodium.LazySodiumAndroid
import com.goterl.lazysodium.SodiumAndroid
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.Mac
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener

private const val STATE_VERSION = 2
private const val LEGACY_STATE_VERSION = 1
private const val PAIRWISE_KEY_ID = "pairwise-v1"
private const val MAX_SAFE_COUNTER = 9_007_199_254_740_991L
private val ISO_UTC_PATTERN = Regex(
  "^(\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2})(?:\\.\\d{1,9})?Z$",
)

private fun canonicalWireTimestamp(value: String): String {
  val match = ISO_UTC_PATTERN.matchEntire(value) ?: error("信封时间格式无效")
  val canonical = match.groupValues[1] + "Z"
  val parser = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
    isLenient = false
    timeZone = TimeZone.getTimeZone("UTC")
  }
  require(parser.parse(canonical) != null) { "信封时间格式无效" }
  return canonical
}

private data class IdentityState(
  val deviceId: String,
  val signingPublicKey: String,
  val signingSecretKey: String,
  val encryptionPublicKey: String,
  val encryptionSecretKey: String,
)

private data class StoredEnvelope(
  val operationId: String,
  val version: Int,
  val envelopeId: String,
  val workspaceId: String,
  val senderDeviceId: String,
  val recipientDeviceId: String,
  val deviceCounter: Long,
  val kind: String,
  val keyId: String,
  val nonce: String,
  val ciphertext: String,
  val signature: String,
  val createdAt: String,
  val expiresAt: String,
) {
  fun bridgeValue(): Map<String, Any> = mapOf(
    "version" to version,
    "envelope_id" to envelopeId,
    "workspace_id" to workspaceId,
    "sender_device_id" to senderDeviceId,
    "recipient_device_id" to recipientDeviceId,
    "device_counter" to deviceCounter,
    "kind" to kind,
    "key_id" to keyId,
    "nonce" to nonce,
    "ciphertext" to ciphertext,
    "signature" to signature,
    "created_at" to createdAt,
    "expires_at" to expiresAt,
  )

  fun toJson(): JSONObject = JSONObject()
    .put("operationId", operationId)
    .put("version", version)
    .put("envelopeId", envelopeId)
    .put("workspaceId", workspaceId)
    .put("senderDeviceId", senderDeviceId)
    .put("recipientDeviceId", recipientDeviceId)
    .put("deviceCounter", deviceCounter)
    .put("kind", kind)
    .put("keyId", keyId)
    .put("nonce", nonce)
    .put("ciphertext", ciphertext)
    .put("signature", signature)
    .put("createdAt", createdAt)
    .put("expiresAt", expiresAt)

  companion object {
    fun fromJson(value: JSONObject) = StoredEnvelope(
      operationId = value.getString("operationId"),
      version = value.getInt("version"),
      envelopeId = value.getString("envelopeId"),
      workspaceId = value.getString("workspaceId"),
      senderDeviceId = value.getString("senderDeviceId"),
      recipientDeviceId = value.getString("recipientDeviceId"),
      deviceCounter = value.getLong("deviceCounter"),
      kind = value.getString("kind"),
      keyId = value.getString("keyId"),
      nonce = value.getString("nonce"),
      ciphertext = value.getString("ciphertext"),
      signature = value.getString("signature"),
      createdAt = value.getString("createdAt"),
      expiresAt = value.getString("expiresAt"),
    )
  }
}

private data class WorkspaceState(
  val workspaceId: String,
  val hubDeviceId: String,
  val mobileDeviceId: String,
  val keyId: String,
  val contentKey: String,
  val peerSigningPublicKey: String,
  var nextCounter: Long,
  val acceptedCounters: MutableMap<String, Long>,
  val envelopes: MutableMap<String, StoredEnvelope>,
)

private data class SecureState(
  var identity: IdentityState? = null,
  val workspaces: MutableMap<String, WorkspaceState> = mutableMapOf(),
)

private class SecureStateStore(private val context: Context) {
  private val preferences = context.getSharedPreferences(
    "tliao_secure_core",
    Context.MODE_PRIVATE,
  )
  private val keyAlias = context.packageName + ".securecore.state-v1"

  private fun wrappingKey(): SecretKey {
    val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    (keyStore.getKey(keyAlias, null) as? SecretKey)?.let { return it }
    val generator = KeyGenerator.getInstance(
      KeyProperties.KEY_ALGORITHM_AES,
      "AndroidKeyStore",
    )
    generator.init(
      KeyGenParameterSpec.Builder(
        keyAlias,
        KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
      )
        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
        .setKeySize(256)
        .setRandomizedEncryptionRequired(true)
        .build(),
    )
    return generator.generateKey()
  }

  fun load(): SecureState {
    val wrapped = preferences.getString("wrapped_state_v1", null) ?: return SecureState()
    try {
      val bytes = decodeBase64(wrapped, null, "安全状态")
      require(bytes.size > 12 + 16) { "安全状态过短" }
      val nonce = bytes.copyOfRange(0, 12)
      val ciphertext = bytes.copyOfRange(12, bytes.size)
      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.DECRYPT_MODE, wrappingKey(), GCMParameterSpec(128, nonce))
      cipher.updateAAD("tliao-secure-core-state-v1".toByteArray(StandardCharsets.UTF_8))
      return decodeState(JSONObject(String(cipher.doFinal(ciphertext), StandardCharsets.UTF_8)))
    } catch (error: Exception) {
      throw IllegalStateException("手机安全状态无法解锁或已损坏", error)
    }
  }

  fun save(state: SecureState) {
    try {
      val plaintext = encodeState(state).toString().toByteArray(StandardCharsets.UTF_8)
      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.ENCRYPT_MODE, wrappingKey())
      cipher.updateAAD("tliao-secure-core-state-v1".toByteArray(StandardCharsets.UTF_8))
      val wrapped = cipher.iv + cipher.doFinal(plaintext)
      check(
        preferences.edit()
          .putString("wrapped_state_v1", encodeBase64(wrapped))
          .commit(),
      ) { "安全状态写入失败" }
    } catch (error: Exception) {
      throw IllegalStateException("无法保存手机安全状态", error)
    }
  }

  private fun encodeState(state: SecureState): JSONObject {
    val root = JSONObject().put("version", STATE_VERSION)
    state.identity?.let {
      root.put(
        "identity",
        JSONObject()
          .put("deviceId", it.deviceId)
          .put("signingPublicKey", it.signingPublicKey)
          .put("signingSecretKey", it.signingSecretKey)
          .put("encryptionPublicKey", it.encryptionPublicKey)
          .put("encryptionSecretKey", it.encryptionSecretKey),
      )
    }
    val workspaces = JSONObject()
    state.workspaces.forEach { (id, workspace) ->
      val counters = JSONObject()
      workspace.acceptedCounters.forEach { (sender, counter) ->
        counters.put(sender, counter)
      }
      val envelopes = JSONObject()
      workspace.envelopes.forEach { (operationId, envelope) ->
        envelopes.put(operationId, envelope.toJson())
      }
      workspaces.put(
        id,
        JSONObject()
          .put("workspaceId", workspace.workspaceId)
          .put("hubDeviceId", workspace.hubDeviceId)
          .put("mobileDeviceId", workspace.mobileDeviceId)
          .put("keyId", workspace.keyId)
          .put("contentKey", workspace.contentKey)
          .put("peerSigningPublicKey", workspace.peerSigningPublicKey)
          .put("nextCounter", workspace.nextCounter)
          .put("acceptedCounters", counters)
          .put("envelopes", envelopes),
      )
    }
    return root.put("workspaces", workspaces)
  }

  private fun decodeState(root: JSONObject): SecureState {
    val storedVersion = root.getInt("version")
    require(storedVersion in LEGACY_STATE_VERSION..STATE_VERSION) {
      "安全状态版本不受支持"
    }
    val identityJson = root.optJSONObject("identity")
    val identity = identityJson?.let {
      IdentityState(
        deviceId = it.getString("deviceId"),
        signingPublicKey = it.getString("signingPublicKey"),
        signingSecretKey = it.getString("signingSecretKey"),
        encryptionPublicKey = it.getString("encryptionPublicKey"),
        encryptionSecretKey = it.getString("encryptionSecretKey"),
      )
    }
    val result = SecureState(identity)
    val workspaces = root.optJSONObject("workspaces") ?: JSONObject()
    workspaces.keys().forEach { id ->
      val item = workspaces.getJSONObject(id)
      val counters = mutableMapOf<String, Long>()
      // v1 committed the replay counter before the decrypted projection was
      // durably saved. A cache failure could therefore permanently reject the
      // same envelope on retry. Clear those legacy counters once; v2 commits
      // them only after the TypeScript sync cache has completed successfully.
      if (storedVersion >= STATE_VERSION) {
        item.optJSONObject("acceptedCounters")?.let { values ->
          values.keys().forEach { sender -> counters[sender] = values.getLong(sender) }
        }
      }
      val envelopes = mutableMapOf<String, StoredEnvelope>()
      item.optJSONObject("envelopes")?.let { values ->
        values.keys().forEach { operationId ->
          envelopes[operationId] = StoredEnvelope.fromJson(values.getJSONObject(operationId))
        }
      }
      result.workspaces[id] = WorkspaceState(
        workspaceId = item.getString("workspaceId"),
        hubDeviceId = item.getString("hubDeviceId"),
        mobileDeviceId = item.getString("mobileDeviceId"),
        keyId = item.getString("keyId"),
        contentKey = item.getString("contentKey"),
        peerSigningPublicKey = item.getString("peerSigningPublicKey"),
        nextCounter = item.getLong("nextCounter"),
        acceptedCounters = counters,
        envelopes = envelopes,
      )
    }
    return result
  }
}

private class AndroidSecureCore(private val context: Context) {
  private val lock = Any()
  private val store = SecureStateStore(context)
  private val sodium = LazySodiumAndroid(SodiumAndroid(), StandardCharsets.UTF_8)

  private fun publicIdentity(identity: IdentityState): Map<String, Any> = mapOf(
    "deviceId" to identity.deviceId,
    "keyId" to "identity-v1",
    "signingPublicKey" to identity.signingPublicKey,
    "encryptionPublicKey" to identity.encryptionPublicKey,
  )

  fun ensureIdentity(): Map<String, Any> = synchronized(lock) {
    val state = store.load()
    state.identity?.let { return@synchronized publicIdentity(it) }
    val signingPublic = ByteArray(32)
    val signingSecret = ByteArray(64)
    check(sodium.cryptoSignKeypair(signingPublic, signingSecret)) {
      "无法生成Ed25519设备身份"
    }
    val encryptionSecret = sodium.randomBytesBuf(32)
    val encryptionPublic = ByteArray(32)
    check(sodium.cryptoScalarMultBase(encryptionPublic, encryptionSecret)) {
      "无法生成X25519设备身份"
    }
    val identity = IdentityState(
      deviceId = UUID.randomUUID().toString().lowercase(),
      signingPublicKey = encodeBase64(signingPublic),
      signingSecretKey = encodeBase64(signingSecret),
      encryptionPublicKey = encodeBase64(encryptionPublic),
      encryptionSecretKey = encodeBase64(encryptionSecret),
    )
    state.identity = identity
    store.save(state)
    publicIdentity(identity)
  }

  fun publicIdentityIfPresent(): Map<String, Any>? = synchronized(lock) {
    store.load().identity?.let(::publicIdentity)
  }

  private fun sign(message: ByteArray, identity: IdentityState): String {
    val signature = ByteArray(64)
    val secret = decodeBase64(identity.signingSecretKey, 64, "设备签名私钥")
    check(sodium.cryptoSignDetached(signature, message, message.size.toLong(), secret)) {
      "设备签名失败"
    }
    return encodeBase64(signature)
  }

  fun signRequest(input: Map<String, Any?>): String = synchronized(lock) {
    val identity = store.load().identity ?: error("手机设备身份尚未创建")
    val digest = requiredString(input, "bodySha256").lowercase()
    require(Regex("^[0-9a-f]{64}$").matches(digest)) { "请求正文摘要无效" }
    val message = listOf(
      requiredString(input, "method").uppercase(),
      requiredString(input, "path"),
      requiredString(input, "requestId"),
      requiredString(input, "idempotencyKey"),
      requiredCounter(input, "deviceCounter").toString(),
      digest,
    ).joinToString("\n")
    sign(message.toByteArray(StandardCharsets.UTF_8), identity)
  }

  fun signWebSocketChallenge(challenge: String, deviceId: String): String = synchronized(lock) {
    val identity = store.load().identity ?: error("手机设备身份尚未创建")
    require(identity.deviceId == deviceId) { "WebSocket设备身份不匹配" }
    sign("tliao-ws-v1\n$challenge\n$deviceId".toByteArray(StandardCharsets.UTF_8), identity)
  }

  fun verifyDetachedSignature(message: String, signatureText: String, publicKeyText: String): Boolean {
    val signature = decodeBase64(signatureText, 64, "发布清单签名")
    val publicKey = decodeBase64(publicKeyText, 32, "发布公钥")
    val bytes = message.toByteArray(StandardCharsets.UTF_8)
    return sodium.cryptoSignVerifyDetached(signature, bytes, bytes.size, publicKey)
  }

  fun derivePairingKey(input: Map<String, Any?>): Map<String, Any> = synchronized(lock) {
    val state = store.load()
    val identity = state.identity ?: error("手机设备身份尚未创建")
    val workspaceId = requiredString(input, "workspaceId")
    val hubDeviceId = requiredString(input, "hubDeviceId")
    val mobileDeviceId = requiredString(input, "mobileDeviceId")
    require(mobileDeviceId == identity.deviceId) { "配对手机身份不匹配" }
    val localSecret = decodeBase64(identity.encryptionSecretKey, 32, "设备协商私钥")
    val peerPublic = decodeBase64(
      requiredString(input, "peerEncryptionPublicKey"),
      32,
      "电脑协商公钥",
    )
    val peerSigning = decodeBase64(
      requiredString(input, "peerSigningPublicKey"),
      32,
      "电脑签名公钥",
    )
    val shared = ByteArray(32)
    check(sodium.cryptoScalarMult(shared, localSecret, peerPublic)) {
      "无法与电脑建立安全密钥"
    }
    val salt = MessageDigest.getInstance("SHA-256").digest(
      "tliao-relay-v1\u0000$workspaceId".toByteArray(StandardCharsets.UTF_8),
    )
    val info = "pairwise-content-key\u0000$workspaceId\u0000$hubDeviceId\u0000$mobileDeviceId"
      .toByteArray(StandardCharsets.UTF_8)
    val contentKey = hkdfSha256(shared, salt, info, 32)
    val previous = state.workspaces[workspaceId]
    state.workspaces[workspaceId] = WorkspaceState(
      workspaceId = workspaceId,
      hubDeviceId = hubDeviceId,
      mobileDeviceId = mobileDeviceId,
      keyId = PAIRWISE_KEY_ID,
      contentKey = encodeBase64(contentKey),
      peerSigningPublicKey = encodeBase64(peerSigning),
      nextCounter = previous?.nextCounter ?: 1,
      acceptedCounters = previous?.acceptedCounters ?: mutableMapOf(),
      envelopes = previous?.envelopes ?: mutableMapOf(),
    )
    store.save(state)
    mapOf("keyId" to PAIRWISE_KEY_ID)
  }

  fun sealEnvelope(input: Map<String, Any?>): Map<String, Any> = synchronized(lock) {
    val state = store.load()
    val identity = state.identity ?: error("手机设备身份尚未创建")
    val operationId = requiredString(input, "operationId")
    val workspaceId = requiredString(input, "workspaceId")
    val workspace = state.workspaces[workspaceId] ?: error("此工作区尚未完成安全配对")
    workspace.envelopes[operationId]?.let { return@synchronized it.bridgeValue() }
    val envelopeId = requiredString(input, "envelopeId")
    require(runCatching { UUID.fromString(envelopeId) }.isSuccess) { "信封编号无效" }
    val sender = requiredString(input, "senderDeviceId")
    val recipient = requiredString(input, "recipientDeviceId")
    val kind = requiredString(input, "kind")
    val keyId = requiredString(input, "keyId")
    require(
      sender == identity.deviceId &&
        sender == workspace.mobileDeviceId &&
        recipient == workspace.hubDeviceId &&
        kind == "command" &&
        keyId == workspace.keyId,
    ) { "信封路由或密钥不匹配" }
    val counter = workspace.nextCounter
    require(counter in 1..MAX_SAFE_COUNTER) { "设备计数器已超出安全范围" }
    val createdAt = canonicalWireTimestamp(requiredString(input, "createdAt"))
    val expiresAt = canonicalWireTimestamp(requiredString(input, "expiresAt"))
    val plaintext = canonicalJson(requiredString(input, "plaintextJson"))
      .toByteArray(StandardCharsets.UTF_8)
    val aadValues = mutableMapOf<String, Any?>(
      "version" to 1,
      "envelope_id" to envelopeId,
      "workspace_id" to workspaceId,
      "sender_device_id" to sender,
      "recipient_device_id" to recipient,
      "device_counter" to counter,
      "kind" to kind,
      "key_id" to keyId,
      "created_at" to createdAt,
      "expires_at" to expiresAt,
    )
    val aad = canonicalJson(aadValues).toByteArray(StandardCharsets.UTF_8)
    val nonce = sodium.randomBytesBuf(24)
    val ciphertext = ByteArray(plaintext.size + 16)
    val ciphertextLength = longArrayOf(0)
    val key = decodeBase64(workspace.contentKey, 32, "配对内容密钥")
    check(
      sodium.cryptoAeadXChaCha20Poly1305IetfEncrypt(
        ciphertext,
        ciphertextLength,
        plaintext,
        plaintext.size.toLong(),
        aad,
        aad.size.toLong(),
        null,
        nonce,
        key,
      ),
    ) { "聊天内容加密失败" }
    val nonce64 = encodeBase64(nonce)
    val ciphertext64 = encodeBase64(ciphertext.copyOf(ciphertextLength[0].toInt()))
    val signable = aadValues.toMutableMap().apply {
      put("nonce", nonce64)
      put("ciphertext", ciphertext64)
    }
    val signature = sign(
      canonicalJson(signable).toByteArray(StandardCharsets.UTF_8),
      identity,
    )
    val stored = StoredEnvelope(
      operationId = operationId,
      version = 1,
      envelopeId = envelopeId,
      workspaceId = workspaceId,
      senderDeviceId = sender,
      recipientDeviceId = recipient,
      deviceCounter = counter,
      kind = kind,
      keyId = keyId,
      nonce = nonce64,
      ciphertext = ciphertext64,
      signature = signature,
      createdAt = createdAt,
      expiresAt = expiresAt,
    )
    workspace.nextCounter += 1
    workspace.envelopes[operationId] = stored
    pruneEnvelopes(workspace.envelopes)
    state.workspaces[workspaceId] = workspace
    store.save(state)
    stored.bridgeValue()
  }

  fun openEnvelope(envelope: Map<String, Any?>): Map<String, Any> = synchronized(lock) {
    val state = store.load()
    val workspaceId = requiredString(envelope, "workspace_id")
    val workspace = state.workspaces[workspaceId] ?: error("此工作区尚未完成安全配对")
    val sender = requiredString(envelope, "sender_device_id")
    val recipient = requiredString(envelope, "recipient_device_id")
    val counter = requiredCounter(envelope, "device_counter")
    require(
      sender == workspace.hubDeviceId &&
        recipient == workspace.mobileDeviceId &&
        requiredString(envelope, "key_id") == workspace.keyId &&
        requiredString(envelope, "kind") in setOf("event", "snapshot"),
    ) { "收到的信封不属于此手机" }
    require(counter > (workspace.acceptedCounters[sender] ?: 0)) {
      "已拒绝重复或乱序的加密信封"
    }
    val aadFields = listOf(
      "version", "envelope_id", "workspace_id", "sender_device_id",
      "recipient_device_id", "device_counter", "kind", "key_id",
      "created_at", "expires_at",
    )
    val aadValues = mutableMapOf<String, Any?>()
    aadFields.forEach { field ->
      require(envelope.containsKey(field)) { "加密信封缺少字段：$field" }
      aadValues[field] = envelope[field]
    }
    val signable = aadValues.toMutableMap().apply {
      put("nonce", requiredString(envelope, "nonce"))
      put("ciphertext", requiredString(envelope, "ciphertext"))
    }
    val signature = decodeBase64(requiredString(envelope, "signature"), 64, "信封签名")
    val peerSigning = decodeBase64(workspace.peerSigningPublicKey, 32, "电脑签名公钥")
    val signingBytes = canonicalJson(signable).toByteArray(StandardCharsets.UTF_8)
    check(sodium.cryptoSignVerifyDetached(signature, signingBytes, signingBytes.size, peerSigning)) {
      "电脑事件签名验证失败"
    }
    val nonce = decodeBase64(requiredString(envelope, "nonce"), 24, "信封nonce")
    val ciphertext = decodeBase64(requiredString(envelope, "ciphertext"), null, "信封密文")
    require(ciphertext.size >= 16) { "信封密文格式无效" }
    val aad = canonicalJson(aadValues).toByteArray(StandardCharsets.UTF_8)
    val plaintext = ByteArray(ciphertext.size - 16)
    val plaintextLength = longArrayOf(0)
    val key = decodeBase64(workspace.contentKey, 32, "配对内容密钥")
    check(
      sodium.cryptoAeadXChaCha20Poly1305IetfDecrypt(
        plaintext,
        plaintextLength,
        null,
        ciphertext,
        ciphertext.size.toLong(),
        aad,
        aad.size.toLong(),
        nonce,
        key,
      ),
    ) { "信封密文校验失败" }
    val plaintextJson = String(
      plaintext.copyOf(plaintextLength[0].toInt()),
      StandardCharsets.UTF_8,
    )
    canonicalJson(plaintextJson)
    mapOf(
      "plaintextJson" to plaintextJson,
      "senderDeviceId" to sender,
      "deviceCounter" to counter,
    )
  }

  fun commitOpenedEnvelope(input: Map<String, Any?>) = synchronized(lock) {
    val state = store.load()
    val workspaceId = requiredString(input, "workspaceId")
    val workspace = state.workspaces[workspaceId]
      ?: error("此工作区尚未完成安全配对")
    val sender = requiredString(input, "senderDeviceId")
    val counter = requiredCounter(input, "deviceCounter")
    require(sender == workspace.hubDeviceId) { "信封发送方与工作区不匹配" }
    val previous = workspace.acceptedCounters[sender] ?: 0
    require(counter >= previous) { "不能回退已提交的信封计数器" }
    if (counter == previous) return@synchronized
    workspace.acceptedCounters[sender] = counter
    state.workspaces[workspaceId] = workspace
    store.save(state)
  }

  fun deleteWorkspaceKeys(workspaceId: String) = synchronized(lock) {
    val state = store.load()
    state.workspaces.remove(workspaceId)
    store.save(state)
  }

  private fun pruneEnvelopes(envelopes: MutableMap<String, StoredEnvelope>) {
    if (envelopes.size <= 1024) return
    envelopes.values
      .sortedWith(compareBy<StoredEnvelope> { it.expiresAt }.thenBy { it.operationId })
      .take(envelopes.size - 1024)
      .forEach { envelopes.remove(it.operationId) }
  }
}

class TliaoSecureCore : Module() {
  private val core: AndroidSecureCore by lazy {
    val context = appContext.reactContext ?: error("Android上下文不可用")
    AndroidSecureCore(context)
  }

  override fun definition() = ModuleDefinition {
    Name("TliaoSecureCore")

    AsyncFunction("ensureDeviceIdentity") { core.ensureIdentity() }
    AsyncFunction("getPublicIdentity") { core.publicIdentityIfPresent() }
    AsyncFunction("signRequest") { input: Map<String, Any?> -> core.signRequest(input) }
    AsyncFunction("signWebSocketChallenge") { challenge: String, deviceId: String ->
      core.signWebSocketChallenge(challenge, deviceId)
    }
    AsyncFunction("verifyDetachedSignature") {
      message: String, signature: String, publicKey: String ->
      core.verifyDetachedSignature(message, signature, publicKey)
    }
    AsyncFunction("derivePairingKey") { input: Map<String, Any?> ->
      core.derivePairingKey(input)
    }
    AsyncFunction("sealEnvelope") { input: Map<String, Any?> -> core.sealEnvelope(input) }
    AsyncFunction("openEnvelope") { input: Map<String, Any?> -> core.openEnvelope(input) }
    AsyncFunction("commitOpenedEnvelope") { input: Map<String, Any?> ->
      core.commitOpenedEnvelope(input)
    }
    AsyncFunction("deleteWorkspaceKeys") { workspaceId: String ->
      core.deleteWorkspaceKeys(workspaceId)
    }
  }
}

private fun requiredString(input: Map<String, Any?>, key: String): String {
  val value = input[key] as? String
  require(!value.isNullOrEmpty()) { "缺少参数：$key" }
  return value
}

private fun requiredCounter(input: Map<String, Any?>, key: String): Long {
  val value = (input[key] as? Number)?.toLong()
  require(value != null && value in 1..MAX_SAFE_COUNTER) { "设备计数器无效" }
  return value
}

private fun encodeBase64(value: ByteArray): String =
  Base64.encodeToString(value, Base64.NO_WRAP)

private fun decodeBase64(value: String, length: Int?, name: String): ByteArray {
  val decoded = try {
    Base64.decode(value, Base64.NO_WRAP)
  } catch (error: IllegalArgumentException) {
    throw IllegalArgumentException("${name}格式无效", error)
  }
  require(length == null || decoded.size == length) { "${name}格式无效" }
  return decoded
}

private fun hkdfSha256(
  inputKeyMaterial: ByteArray,
  salt: ByteArray,
  info: ByteArray,
  outputLength: Int,
): ByteArray {
  val extract = Mac.getInstance("HmacSHA256")
  extract.init(SecretKeySpec(salt, "HmacSHA256"))
  val pseudoRandomKey = extract.doFinal(inputKeyMaterial)
  val output = ByteArray(outputLength)
  var previous = ByteArray(0)
  var offset = 0
  var block = 1
  while (offset < outputLength) {
    require(block <= 255) { "HKDF输出过长" }
    val expand = Mac.getInstance("HmacSHA256")
    expand.init(SecretKeySpec(pseudoRandomKey, "HmacSHA256"))
    expand.update(previous)
    expand.update(info)
    expand.update(block.toByte())
    previous = expand.doFinal()
    val take = minOf(previous.size, outputLength - offset)
    previous.copyInto(output, offset, 0, take)
    offset += take
    block += 1
  }
  return output
}

private fun canonicalJson(json: String): String = canonicalJson(JSONTokener(json).nextValue())

private fun canonicalJson(value: Any?): String = when (value) {
  null, JSONObject.NULL -> "null"
  is Boolean -> if (value) "true" else "false"
  is Byte, is Short, is Int, is Long -> value.toString()
  is Float -> {
    require(value.isFinite()) { "协议JSON不允许NaN或Infinity" }
    canonicalNumber(value.toDouble())
  }
  is Double -> {
    require(value.isFinite()) { "协议JSON不允许NaN或Infinity" }
    canonicalNumber(value)
  }
  is Number -> canonicalNumber(value.toDouble())
  is String -> quoteJson(value)
  is JSONObject -> value.keys().asSequence().toList().sorted().joinToString(
    prefix = "{",
    postfix = "}",
    separator = ",",
  ) { key -> "${quoteJson(key)}:${canonicalJson(value.get(key))}" }
  is JSONArray -> (0 until value.length()).joinToString(
    prefix = "[",
    postfix = "]",
    separator = ",",
  ) { index -> canonicalJson(value.get(index)) }
  is Map<*, *> -> value.entries.associate { entry ->
    (entry.key as? String ?: error("协议JSON对象键必须是字符串")) to entry.value
  }.toSortedMap().entries.joinToString(
    prefix = "{",
    postfix = "}",
    separator = ",",
  ) { (key, item) -> "${quoteJson(key)}:${canonicalJson(item)}" }
  is Iterable<*> -> value.joinToString(
    prefix = "[",
    postfix = "]",
    separator = ",",
  ) { canonicalJson(it) }
  else -> error("协议JSON包含不支持的类型")
}

private fun canonicalNumber(value: Double): String {
  require(value.isFinite()) { "协议JSON不允许NaN或Infinity" }
  val long = value.toLong()
  if (value == long.toDouble()) return long.toString()
  return value.toString().replace("E", "e").replace("e+", "e")
}

private fun quoteJson(value: String): String = buildString {
  append('"')
  value.forEach { character ->
    when (character) {
      '"' -> append("\\\"")
      '\\' -> append("\\\\")
      '\b' -> append("\\b")
      '\u000C' -> append("\\f")
      '\n' -> append("\\n")
      '\r' -> append("\\r")
      '\t' -> append("\\t")
      else -> if (character.code < 0x20) {
        append("\\u")
        append(character.code.toString(16).padStart(4, '0'))
      } else {
        append(character)
      }
    }
  }
  append('"')
}
