import CryptoKit
import ExpoModulesCore
import Foundation
import Security
import SQLCipher

private let cachePayloadLimit = 16 * 1024 * 1024
private let cacheSqliteTransient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

private enum EncryptedCacheFailure: Error, LocalizedError {
  case invalid(String)
  case storage(String)

  var errorDescription: String? {
    switch self {
    case .invalid(let message), .storage(let message): return message
    }
  }
}

private final class CacheKeyStore {
  private let service =
    (Bundle.main.bundleIdentifier ?? "com.tliao.mobile") + ".encryptedcache"

  private func account(_ workspaceId: String) -> String {
    SHA256.hash(data: Data(workspaceId.utf8)).map { String(format: "%02x", $0) }.joined()
  }

  func loadOrCreate(_ workspaceId: String) throws -> Data {
    let account = account(workspaceId)
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
      kSecReturnData as String: true,
      kSecMatchLimit as String: kSecMatchLimitOne,
    ]
    var value: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &value)
    if status == errSecSuccess, let key = value as? Data, key.count == 32 {
      return key
    }
    guard status == errSecItemNotFound else {
      throw EncryptedCacheFailure.storage("无法读取加密缓存密钥")
    }
    var key = Data(count: 32)
    let randomStatus = key.withUnsafeMutableBytes {
      SecRandomCopyBytes(kSecRandomDefault, 32, $0.baseAddress!)
    }
    guard randomStatus == errSecSuccess else {
      throw EncryptedCacheFailure.storage("无法生成加密缓存密钥")
    }
    let insert: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account,
      kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
      kSecValueData as String: key,
    ]
    guard SecItemAdd(insert as CFDictionary, nil) == errSecSuccess else {
      throw EncryptedCacheFailure.storage("无法保存加密缓存密钥")
    }
    return key
  }

  func delete(_ workspaceId: String) throws {
    let query: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccount as String: account(workspaceId),
    ]
    let status = SecItemDelete(query as CFDictionary)
    guard status == errSecSuccess || status == errSecItemNotFound else {
      throw EncryptedCacheFailure.storage("无法删除加密缓存密钥")
    }
  }
}

private final class AppleEncryptedCache {
  private let keys = CacheKeyStore()
  private let lock = NSLock()

  private func validateWorkspace(_ workspaceId: String) throws {
    guard !workspaceId.isEmpty, workspaceId.utf8.count <= 128 else {
      throw EncryptedCacheFailure.invalid("工作区编号无效")
    }
  }

  private func databaseURL(_ workspaceId: String) throws -> URL {
    try validateWorkspace(workspaceId)
    let root = try FileManager.default.url(
      for: .applicationSupportDirectory,
      in: .userDomainMask,
      appropriateFor: nil,
      create: true
    ).appendingPathComponent("tliao-mobile-cache", isDirectory: true)
    try FileManager.default.createDirectory(
      at: root, withIntermediateDirectories: true,
      attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
    )
    let name = SHA256.hash(data: Data(workspaceId.utf8))
      .map { String(format: "%02x", $0) }.joined() + ".db"
    return root.appendingPathComponent(name)
  }

  private func execute(_ db: OpaquePointer?, _ sql: String) throws {
    var error: UnsafeMutablePointer<Int8>?
    guard sqlite3_exec(db, sql, nil, nil, &error) == SQLITE_OK else {
      if let error { sqlite3_free(error) }
      throw EncryptedCacheFailure.storage("加密缓存数据库操作失败")
    }
  }

  private func bindText(
    _ statement: OpaquePointer?, _ index: Int32, _ value: String
  ) throws {
    let result = value.withCString {
      sqlite3_bind_text(statement, index, $0, -1, cacheSqliteTransient)
    }
    guard result == SQLITE_OK else {
      throw EncryptedCacheFailure.storage("无法绑定加密缓存参数")
    }
  }

  private func withDatabase<T>(
    _ workspaceId: String,
    operation: (OpaquePointer?) throws -> T
  ) throws -> T {
    let url = try databaseURL(workspaceId)
    let key = try keys.loadOrCreate(workspaceId)
    var db: OpaquePointer?
    guard sqlite3_open_v2(
      url.path, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nil
    ) == SQLITE_OK else {
      sqlite3_close(db)
      throw EncryptedCacheFailure.storage("无法打开加密缓存")
    }
    defer { sqlite3_close(db) }
    let keyResult = key.withUnsafeBytes { bytes in
      sqlite3_key(db, bytes.baseAddress, Int32(key.count))
    }
    guard keyResult == SQLITE_OK else {
      throw EncryptedCacheFailure.storage("无法设置加密缓存密钥")
    }
    try execute(db, "SELECT count(*) FROM sqlite_master;")
    var cipherStatement: OpaquePointer?
    guard sqlite3_prepare_v2(db, "PRAGMA cipher_version;", -1, &cipherStatement, nil) == SQLITE_OK,
          sqlite3_step(cipherStatement) == SQLITE_ROW,
          sqlite3_column_text(cipherStatement, 0) != nil
    else {
      sqlite3_finalize(cipherStatement)
      throw EncryptedCacheFailure.storage("当前数据库不是SQLCipher")
    }
    sqlite3_finalize(cipherStatement)
    try execute(db, "PRAGMA journal_mode=WAL;")
    try execute(db, "PRAGMA synchronous=FULL;")
    try execute(
      db,
      """
      CREATE TABLE IF NOT EXISTS sync_cache(
        workspace_id TEXT PRIMARY KEY NOT NULL,
        cursor INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );
      """
    )
    try execute(
      db,
      """
      CREATE TABLE IF NOT EXISTS offline_queue(
        workspace_id TEXT PRIMARY KEY NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );
      """
    )
    return try operation(db)
  }

  func load(_ workspaceId: String) throws -> [String: Any] {
    try lock.withLock {
      try withDatabase(workspaceId) { db in
        var statement: OpaquePointer?
        defer { sqlite3_finalize(statement) }
        guard sqlite3_prepare_v2(
          db,
          "SELECT cursor,payload_json FROM sync_cache WHERE workspace_id=?",
          -1,
          &statement,
          nil
        ) == SQLITE_OK else {
          throw EncryptedCacheFailure.storage("无法读取加密缓存")
        }
        try bindText(statement, 1, workspaceId)
        guard sqlite3_step(statement) == SQLITE_ROW else {
          return ["found": false, "cursor": 0]
        }
        guard let raw = sqlite3_column_text(statement, 1) else {
          throw EncryptedCacheFailure.storage("加密缓存内容已损坏")
        }
        return [
          "found": true,
          "cursor": sqlite3_column_int64(statement, 0),
          "payloadJson": String(cString: raw),
        ]
      }
    }
  }

  func save(_ workspaceId: String, cursor: Int64, payloadJson: String) throws {
    guard cursor >= 0 else { throw EncryptedCacheFailure.invalid("同步游标无效") }
    let bytes = Data(payloadJson.utf8)
    guard !bytes.isEmpty, bytes.count <= cachePayloadLimit,
          (try? JSONSerialization.jsonObject(with: bytes)) is [String: Any]
    else { throw EncryptedCacheFailure.invalid("同步缓存不是有效JSON或体积过大") }
    try lock.withLock {
      try withDatabase(workspaceId) { db in
        try execute(db, "BEGIN IMMEDIATE;")
        do {
          var statement: OpaquePointer?
          defer { sqlite3_finalize(statement) }
          guard sqlite3_prepare_v2(
            db,
            """
            INSERT INTO sync_cache(workspace_id,cursor,payload_json,updated_at)
            VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ON CONFLICT(workspace_id) DO UPDATE SET
              cursor=excluded.cursor,
              payload_json=excluded.payload_json,
              updated_at=excluded.updated_at
            """,
            -1,
            &statement,
            nil
          ) == SQLITE_OK else {
            throw EncryptedCacheFailure.storage("无法准备加密缓存写入")
          }
          try bindText(statement, 1, workspaceId)
          sqlite3_bind_int64(statement, 2, cursor)
          try bindText(statement, 3, payloadJson)
          guard sqlite3_step(statement) == SQLITE_DONE else {
            throw EncryptedCacheFailure.storage("无法写入加密缓存")
          }
          try execute(db, "COMMIT;")
        } catch {
          try? execute(db, "ROLLBACK;")
          throw error
        }
      }
    }
  }

  func loadQueue(_ workspaceId: String) throws -> String {
    try lock.withLock {
      try withDatabase(workspaceId) { db in
        var statement: OpaquePointer?
        defer { sqlite3_finalize(statement) }
        guard sqlite3_prepare_v2(
          db,
          "SELECT payload_json FROM offline_queue WHERE workspace_id=?",
          -1,
          &statement,
          nil
        ) == SQLITE_OK else {
          throw EncryptedCacheFailure.storage("无法读取加密离线队列")
        }
        try bindText(statement, 1, workspaceId)
        guard sqlite3_step(statement) == SQLITE_ROW else { return "[]" }
        guard let raw = sqlite3_column_text(statement, 0) else {
          throw EncryptedCacheFailure.storage("加密离线队列已损坏")
        }
        return String(cString: raw)
      }
    }
  }

  func saveQueue(_ workspaceId: String, payloadJson: String) throws {
    let bytes = Data(payloadJson.utf8)
    guard !bytes.isEmpty, bytes.count <= cachePayloadLimit,
          (try? JSONSerialization.jsonObject(with: bytes)) is [Any]
    else { throw EncryptedCacheFailure.invalid("离线队列不是有效JSON或体积过大") }
    try lock.withLock {
      try withDatabase(workspaceId) { db in
        try execute(db, "BEGIN IMMEDIATE;")
        do {
          var statement: OpaquePointer?
          defer { sqlite3_finalize(statement) }
          guard sqlite3_prepare_v2(
            db,
            """
            INSERT INTO offline_queue(workspace_id,payload_json,updated_at)
            VALUES(?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ON CONFLICT(workspace_id) DO UPDATE SET
              payload_json=excluded.payload_json,
              updated_at=excluded.updated_at
            """,
            -1,
            &statement,
            nil
          ) == SQLITE_OK else {
            throw EncryptedCacheFailure.storage("无法准备离线队列写入")
          }
          try bindText(statement, 1, workspaceId)
          try bindText(statement, 2, payloadJson)
          guard sqlite3_step(statement) == SQLITE_DONE else {
            throw EncryptedCacheFailure.storage("无法写入加密离线队列")
          }
          try execute(db, "COMMIT;")
        } catch {
          try? execute(db, "ROLLBACK;")
          throw error
        }
      }
    }
  }

  func clear(_ workspaceId: String) throws {
    try lock.withLock {
      let url = try databaseURL(workspaceId)
      for suffix in ["", "-wal", "-shm"] {
        try? FileManager.default.removeItem(atPath: url.path + suffix)
      }
      try keys.delete(workspaceId)
    }
  }
}

public final class TliaoEncryptedCache: Module {
  private let cache = AppleEncryptedCache()

  public func definition() -> ModuleDefinition {
    Name("TliaoEncryptedCache")
    AsyncFunction("load") { (workspaceId: String) throws -> [String: Any] in
      try self.cache.load(workspaceId)
    }
    AsyncFunction("save") {
      (workspaceId: String, cursor: Int64, payloadJson: String) throws in
      try self.cache.save(workspaceId, cursor: cursor, payloadJson: payloadJson)
    }
    AsyncFunction("clear") { (workspaceId: String) throws in
      try self.cache.clear(workspaceId)
    }
    AsyncFunction("loadQueue") { (workspaceId: String) throws -> String in
      try self.cache.loadQueue(workspaceId)
    }
    AsyncFunction("saveQueue") { (workspaceId: String, payloadJson: String) throws in
      try self.cache.saveQueue(workspaceId, payloadJson: payloadJson)
    }
  }
}
