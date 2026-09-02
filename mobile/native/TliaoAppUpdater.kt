package com.tliao.mobile

import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import expo.modules.kotlin.Promise
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

private const val MAX_APK_BYTES = 250L * 1024L * 1024L

class TliaoAppUpdater : Module() {
  private val context
    get() = appContext.reactContext ?: error("Android上下文不可用")

  override fun definition() = ModuleDefinition {
    Name("TliaoAppUpdater")

    AsyncFunction("getRuntimeInfo") {
      val packageInfo = context.packageManager.getPackageInfo(context.packageName, 0)
      mapOf(
        "packageName" to context.packageName,
        "versionName" to (packageInfo.versionName ?: "unknown"),
        "versionCode" to packageVersionCode(packageInfo),
        "canRequestPackageInstalls" to canRequestPackageInstalls(),
      )
    }

    AsyncFunction("openInstallPermissionSettings") {
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val intent = Intent(
          Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
          Uri.parse("package:${context.packageName}"),
        ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
      }
    }

    AsyncFunction("downloadAndInstall") {
      url: String,
      expectedSha256: String,
      expectedSize: Double,
      expectedVersionCode: Double,
      promise: Promise,
      ->
      Thread {
        try {
          val result = downloadAndValidate(
            url,
            expectedSha256.lowercase(),
            expectedSize.toLong(),
            expectedVersionCode.toLong(),
          )
          val apkUri = FileProvider.getUriForFile(
            context,
            "${context.packageName}.updates",
            result,
          )
          val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(apkUri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
          context.startActivity(intent)
          promise.resolve(mapOf("openedInstaller" to true))
        } catch (error: Exception) {
          promise.reject("UPDATE_INSTALL_FAILED", error.message ?: "更新安装失败", error)
        }
      }.start()
    }
  }

  private fun canRequestPackageInstalls(): Boolean =
    Build.VERSION.SDK_INT < Build.VERSION_CODES.O ||
      context.packageManager.canRequestPackageInstalls()

  private fun downloadAndValidate(
    rawUrl: String,
    expectedSha256: String,
    expectedSize: Long,
    expectedVersionCode: Long,
  ): File {
    require(Regex("^[0-9a-f]{64}$").matches(expectedSha256)) { "APK摘要格式无效" }
    require(expectedSize in 1..MAX_APK_BYTES) { "APK大小无效" }
    require(expectedVersionCode > currentVersionCode()) { "目标版本不是更新版本" }
    require(canRequestPackageInstalls()) { "请先允许t聊安装来自此来源的应用" }

    var next = URL(rawUrl)
    require(next.protocol == "https") { "APK必须使用HTTPS下载" }
    var connection: HttpURLConnection? = null
    for (redirect in 0..5) {
      connection?.disconnect()
      connection = (next.openConnection() as HttpURLConnection).apply {
        connectTimeout = 15_000
        readTimeout = 60_000
        instanceFollowRedirects = false
        requestMethod = "GET"
        setRequestProperty("Accept", "application/vnd.android.package-archive")
      }
      val status = connection!!.responseCode
      if (status in 300..399) {
        require(redirect < 5) { "更新下载重定向次数过多" }
        val location = connection!!.getHeaderField("Location") ?: error("更新下载重定向无地址")
        next = URL(next, location)
        require(next.protocol == "https") { "更新下载禁止降级为HTTP" }
      } else {
        require(status == 200) { "更新下载失败（HTTP $status）" }
        break
      }
    }
    val active = connection ?: error("无法连接更新服务器")
    require(active.responseCode == 200) { "更新下载重定向次数过多" }
    val declaredLength = active.contentLengthLong
    if (declaredLength > 0) require(declaredLength == expectedSize) { "APK下载大小不匹配" }

    val updateDir = File(context.cacheDir, "verified-updates").apply { mkdirs() }
    val partial = File(updateDir, "tliao-update.apk.partial")
    val destination = File(updateDir, "tliao-update.apk")
    partial.delete()
    destination.delete()
    val digest = MessageDigest.getInstance("SHA-256")
    var total = 0L
    active.inputStream.use { input ->
      partial.outputStream().use { output ->
        val buffer = ByteArray(64 * 1024)
        while (true) {
          val count = input.read(buffer)
          if (count < 0) break
          total += count
          require(total <= MAX_APK_BYTES && total <= expectedSize) { "APK下载内容过大" }
          digest.update(buffer, 0, count)
          output.write(buffer, 0, count)
        }
      }
    }
    active.disconnect()
    require(total == expectedSize) { "APK下载不完整" }
    val actualSha256 = digest.digest().joinToString("") { "%02x".format(it) }
    require(actualSha256 == expectedSha256) { "APK完整性校验失败" }
    require(partial.renameTo(destination)) { "无法保存已验证的APK" }
    validatePackage(destination, expectedVersionCode)
    return destination
  }

  @Suppress("DEPRECATION")
  private fun validatePackage(apk: File, expectedVersionCode: Long) {
    val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
      PackageManager.GET_SIGNING_CERTIFICATES
    } else {
      PackageManager.GET_SIGNATURES
    }
    val archive = context.packageManager.getPackageArchiveInfo(apk.absolutePath, flags)
      ?: error("下载文件不是有效的Android安装包")
    require(archive.packageName == context.packageName) { "安装包应用身份不匹配" }
    require(packageVersionCode(archive) == expectedVersionCode) { "安装包版本不匹配" }
    val current = context.packageManager.getPackageInfo(context.packageName, flags)
    require(signingDigests(archive) == signingDigests(current)) { "安装包签名与当前应用不一致" }
  }

  @Suppress("DEPRECATION")
  private fun signingDigests(info: android.content.pm.PackageInfo): Set<String> {
    val signatures = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
      info.signingInfo?.apkContentsSigners?.toList().orEmpty()
    } else {
      info.signatures?.toList().orEmpty()
    }
    require(signatures.isNotEmpty()) { "安装包缺少签名" }
    return signatures.map { signature ->
      MessageDigest.getInstance("SHA-256")
        .digest(signature.toByteArray())
        .joinToString("") { "%02x".format(it) }
    }.toSet()
  }

  private fun currentVersionCode(): Long {
    val info = context.packageManager.getPackageInfo(context.packageName, 0)
    return packageVersionCode(info)
  }

  @Suppress("DEPRECATION")
  private fun packageVersionCode(info: android.content.pm.PackageInfo): Long =
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode
    else info.versionCode.toLong()
}
