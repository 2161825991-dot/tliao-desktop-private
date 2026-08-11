package com.tliao.mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.io.File
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import net.zetetic.database.sqlcipher.SQLiteDatabase
import org.json.JSONObject
import org.json.JSONTokener

private const val CACHE_PAYLOAD_LIMIT = 16 * 1024 * 1024

private class AndroidCacheKeyStore(private val context: Context) {
  private val preferences = context.getSharedPreferences(
    "tliao_encrypted_cache_keys",
    Context.MODE_PRIVATE,
  )
  private val keyAlias = context.packageName + ".encryptedcache.wrap-v1"

  private fun workspaceHash(workspaceId: String): String =
    MessageDigest.getInstance("SHA-256")
      .digest(workspaceId.toByteArray(StandardCharsets.UTF_8))
      .joinToString("") { "%02x".format(it) }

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
        .setRandomizedEncryptionRequired(true)
        .build(),
    )
    return generator.generateKey()
  }

  fun loadOrCreate(workspaceId: String): ByteArray {
    val name = workspaceHash(workspaceId)
    preferences.getString(name, null)?.let { encoded ->
      val wrapped = Base64.decode(encoded, Base64.NO_WRAP)
      require(wrapped.size > 12) { "加密缓存密钥已损坏" }
      return Cipher.getInstance("AES/GCM/NoPadding").run {
        init(
          Cipher.DECRYPT_MODE,
          wrappingKey(),
          GCMParameterSpec(128, wrapped.copyOfRange(0, 12)),
        )
        doFinal(wrapped.copyOfRange(12, wrapped.size))
      }.also { require(it.size == 32) { "加密缓存密钥长度无效" } }
    }
    val key = ByteArray(32).also { SecureRandom().nextBytes(it) }
    val wrapped = Cipher.getInstance("AES/GCM/NoPadding").run {
      init(Cipher.ENCRYPT_MODE, wrappingKey())
      iv + doFinal(key)
    }
    check(
      preferences.edit()
        .putString(name, Base64.encodeToString(wrapped, Base64.NO_WRAP))
        .commit(),
    ) { "无法保存加密缓存密钥" }
    return key
  }

  fun delete(workspaceId: String) {
    check(preferences.edit().remove(workspaceHash(workspaceId)).commit()) {
      "无法删除加密缓存密钥"
    }
  }
}

private class AndroidEncryptedCache(private val context: Context) {
  private val keys = AndroidCacheKeyStore(context)
  private val lock = Any()

  init {
    System.loadLibrary("sqlcipher")
  }

  private fun validateWorkspace(workspaceId: String) {
    require(
      workspaceId.isNotEmpty() &&
        workspaceId.toByteArray(StandardCharsets.UTF_8).size <= 128
    ) {
      "工作区编号无效"
    }
  }

  private fun workspaceHash(workspaceId: String): String =
    MessageDigest.getInstance("SHA-256")
      .digest(workspaceId.toByteArray(StandardCharsets.UTF_8))
      .joinToString("") { "%02x".format(it) }

  private fun databaseFile(workspaceId: String): File {
    validateWorkspace(workspaceId)
    val root = File(context.noBackupFilesDir, "tliao-mobile-cache")
    check(root.exists() || root.mkdirs()) { "无法创建加密缓存目录" }
    return File(root, workspaceHash(workspaceId) + ".db")
  }

  private inline fun <T> withDatabase(workspaceId: String, block: (SQLiteDatabase) -> T): T {
    val database = SQLiteDatabase.openOrCreateDatabase(
      databaseFile(workspaceId),
      keys.loadOrCreate(workspaceId),
      null,
      null,
      null,
    )
    try {
      database.rawQuery("PRAGMA cipher_version", emptyArray<String>()).use { cursor ->
        check(cursor.moveToFirst() && cursor.getString(0).isNotEmpty()) {
          "当前数据库不是SQLCipher"
        }
      }
      database.enableWriteAheadLogging()
      database.execSQL("PRAGMA synchronous=FULL")
      database.execSQL(
        """
        CREATE TABLE IF NOT EXISTS sync_cache(
          workspace_id TEXT PRIMARY KEY NOT NULL,
          cursor INTEGER NOT NULL,
          payload_json TEXT NOT NULL,
          updated_at TEXT NOT NULL
        )
        """.trimIndent(),
      )
      database.execSQL(
        """
        CREATE TABLE IF NOT EXISTS offline_queue(
          workspace_id TEXT PRIMARY KEY NOT NULL,
          payload_json TEXT NOT NULL,
          updated_at TEXT NOT NULL
        )
        """.trimIndent(),
      )
      return block(database)
    } finally {
      database.close()
    }
  }

  fun load(workspaceId: String): Map<String, Any> = synchronized(lock) {
    withDatabase(workspaceId) { database ->
      database.rawQuery(
        "SELECT cursor,payload_json FROM sync_cache WHERE workspace_id=?",
        arrayOf(workspaceId),
      ).use { cursor ->
        if (!cursor.moveToFirst()) return@withDatabase mapOf("found" to false, "cursor" to 0)
        mapOf(
          "found" to true,
          "cursor" to cursor.getLong(0),
          "payloadJson" to cursor.getString(1),
        )
      }
    }
  }

  fun save(workspaceId: String, cursor: Long, payloadJson: String) = synchronized(lock) {
    require(cursor >= 0) { "同步游标无效" }
    val payload = payloadJson.toByteArray(StandardCharsets.UTF_8)
    require(payload.isNotEmpty() && payload.size <= CACHE_PAYLOAD_LIMIT) {
      "同步缓存体积无效"
    }
    require(
      runCatching { JSONTokener(payloadJson).nextValue() is JSONObject }
        .getOrDefault(false),
    ) {
      "同步缓存不是有效JSON"
    }
    withDatabase(workspaceId) { database ->
      database.beginTransaction()
      try {
        database.execSQL(
          """
          INSERT INTO sync_cache(workspace_id,cursor,payload_json,updated_at)
          VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
          ON CONFLICT(workspace_id) DO UPDATE SET
            cursor=excluded.cursor,
            payload_json=excluded.payload_json,
            updated_at=excluded.updated_at
          """.trimIndent(),
          arrayOf(workspaceId, cursor, payloadJson),
        )
        database.setTransactionSuccessful()
      } finally {
        database.endTransaction()
      }
    }
  }

  fun loadQueue(workspaceId: String): String = synchronized(lock) {
    withDatabase(workspaceId) { database ->
      database.rawQuery(
        "SELECT payload_json FROM offline_queue WHERE workspace_id=?",
        arrayOf(workspaceId),
      ).use { cursor -> if (cursor.moveToFirst()) cursor.getString(0) else "[]" }
    }
  }

  fun saveQueue(workspaceId: String, payloadJson: String) = synchronized(lock) {
    val payload = payloadJson.toByteArray(StandardCharsets.UTF_8)
    require(payload.isNotEmpty() && payload.size <= CACHE_PAYLOAD_LIMIT) {
      "离线队列体积无效"
    }
    require(
      runCatching { JSONTokener(payloadJson).nextValue() is org.json.JSONArray }
        .getOrDefault(false),
    ) { "离线队列不是有效JSON" }
    withDatabase(workspaceId) { database ->
      database.beginTransaction()
      try {
        database.execSQL(
          """
          INSERT INTO offline_queue(workspace_id,payload_json,updated_at)
          VALUES(?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
          ON CONFLICT(workspace_id) DO UPDATE SET
            payload_json=excluded.payload_json,
            updated_at=excluded.updated_at
          """.trimIndent(),
          arrayOf(workspaceId, payloadJson),
        )
        database.setTransactionSuccessful()
      } finally {
        database.endTransaction()
      }
    }
  }

  fun clear(workspaceId: String) = synchronized(lock) {
    val database = databaseFile(workspaceId)
    listOf(database, File(database.path + "-wal"), File(database.path + "-shm"))
      .forEach { if (it.exists() && !it.delete()) error("无法删除加密缓存") }
    keys.delete(workspaceId)
  }
}

class TliaoEncryptedCache : Module() {
  private val cache by lazy { AndroidEncryptedCache(appContext.reactContext!!) }

  override fun definition() = ModuleDefinition {
    Name("TliaoEncryptedCache")
    AsyncFunction("load") { workspaceId: String -> cache.load(workspaceId) }
    AsyncFunction("save") { workspaceId: String, cursor: Long, payloadJson: String ->
      cache.save(workspaceId, cursor, payloadJson)
    }
    AsyncFunction("clear") { workspaceId: String -> cache.clear(workspaceId) }
    AsyncFunction("loadQueue") { workspaceId: String -> cache.loadQueue(workspaceId) }
    AsyncFunction("saveQueue") { workspaceId: String, payloadJson: String ->
      cache.saveQueue(workspaceId, payloadJson)
    }
  }
}
