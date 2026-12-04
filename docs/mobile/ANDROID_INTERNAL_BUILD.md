# t聊 Android 内部测试包构建与交付

本文说明 Android ARM64 内部测试包的构建、验签和更新。当前版本、下载入口和 SHA-256 见
[版本基线](../README.md#当前基线)。

## 1. 已验证环境

- Ubuntu 22.04 x86_64
- OpenJDK 17
- Node.js 22
- Android platform 36、build-tools 36.0.0
- Android NDK 27.1.12297006
- CMake 3.22.1
- Expo SDK 57、React Native 0.86.3、Hermes

服务器示例目录：

```text
/srv/tliao/build/android-sdk
/srv/tliao/build/gradle-home
/srv/tliao/build/tliao-src
/srv/tliao/build/artifacts
```

Android SDK、NDK许可必须由有权人员显式接受。仓库和构建日志不得保存服务器密码、
SSH私钥、Relay生产密钥、邮箱密钥或应用商店签名私钥。

## 2. 构建输入

正式嵌入包内的三个地址必须使用 HTTPS：

```bash
export EXPO_PUBLIC_RELAY_URL=https://<relay-host>
export EXPO_PUBLIC_PRIVACY_URL=https://<relay-host>/privacy
export EXPO_PUBLIC_TERMS_URL=https://<relay-host>/terms
```

`EXPO_PUBLIC_*` 是公开配置，会进入客户端。严禁把 Token、Hub管理员凭据、推送私钥、
邮件密钥或数据库密码放入这些变量。

## 3. 一键构建

```bash
export ANDROID_HOME=/srv/tliao/build/android-sdk
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export GRADLE_USER_HOME=/srv/tliao/build/gradle-home
export PATH=/srv/tliao/build/toolchains/node-current/bin:$PATH

./tools/build_android_internal.sh
```

脚本会执行：

1. `npm ci`、TypeScript 检查、移动端测试和 Expo 依赖检查；
2. 从锁文件重新生成Android原生工程；
3. 真实编译Kotlin、CMake、libsodium和SQLCipher；
4. 用Hermes生成字节码，启用R8混淆和资源收缩；
5. 固定只构建`arm64-v8a`；
6. 验证R8没有改名JNA原生字段`com.sun.jna.Pointer.peer`；
7. 验证APK签名、ABI、原生加密库及禁止权限；
8. 拒绝包含原始TS/TSX/Python、Source Map、数据库或密钥文件的包；
9. 输出APK及SHA-256文件到被Git忽略的`artifacts/mobile/`。

4核8GB机器必须保留脚本中的单Worker和2GB JVM限制。实际测试中，未限制并发的R8会
占满内存并拖慢SSH；限制后完整增量构建约3分钟，全量预构建约8分钟。

## 4. 安装包约定

内部包使用包名 `com.tliao.mobile`，最低 API 24，目标 SDK 36，ABI 为 `arm64-v8a`。
覆盖升级必须使用既有测试签名和递增的 `versionCode`。如遇签名冲突，先比对签名证书，
保留原应用及数据用于复验。商店发行需要单独管理正式签名、构建产物和更新通道。

## 5. 真机安装

启用Android手机“开发者选项”和USB调试后：

```bash
adb devices
adb install -r artifacts/mobile/0.1.5-internal/tliao-android-0.1.5-internal-arm64.apk
```

示例针对 0.1.5。下载位置不同则替换 APK 路径。安装前从[版本基线](../README.md#当前基线)核对 SHA-256。安装后至少验证：

- 邮箱登录（生产邮件Provider配置完成后）；
- 扫描桌面配对二维码并核对6位确认码；
- 创建会话、发送消息、收到真实Agent回复；
- 手机/桌面/Relay分别断网和重启后的补拉与去重；
- 撤销手机后无法继续同步，且本地工作区密钥和SQLCipher缓存被清除；
- 连续触发同一发送操作50次，Hub只生成一条消息和一个事件。

## 6. 安全边界

内部包已阻止录音、悬浮窗和旧存储权限。相机仅用于二维码，通知用于消息提醒，
KeyStore/生物识别用于保护设备密钥。APK只含Hermes字节码，不含工程源文件或Source Map。

本地二进制仍可被专业人员逆向，不能承诺“绝对无法逆向”。当前门禁的准确承诺是：普通
用户无法从安装包直接取得原始TS/Kotlin工程、Source Map、生产秘密或桌面管理员凭据。

## 7. 0.1.1启动修复

0.1.0真机首次创建设备身份时曾出现`java.lang.UnsatisfiedLinkError`。构建证据确认R8把
JNA的`Pointer.peer`字段改名，而JNA原生代码必须按原名读取该字段。0.1.1对JNA、
LazySodium及native方法增加保留规则，并让构建脚本同时检查R8 mapping和seeds；字段
未被保留时构建会失败。该修复已通过Release编译、v2签名、ABI、原生库、权限、源码和
敏感信息扫描；真实Android手机已验证设备身份创建成功，并进入“尚未连接电脑”页面。

## 8. 0.1.2应用图标与连接基线

0.1.2加入正式启动图标和Android Adaptive Icon，复用桌面端已确定的t聊品牌图形；
Expo Prebuild生成的`mipmap`与`ic_launcher`资源已实际检查。公网Relay的健康、就绪、
隐私政策和用户协议端点均返回HTTP 200；桌面Hub本机健康检查通过，并能向公网Relay
创建真实5分钟配对二维码。扫码、六位码确认和真实Agent回复仍需在手机上完成最终验收。

## 9. 0.1.3信封重试恢复

0.1.2真机首次同步时，如果密文已通过原生验签解密、但随后写入SQLCipher或页面投影失败，
原生模块会提前持久化入站计数器。客户端游标仍停留在旧值，重试同一信封时就会持续显示
“已拒绝重复或乱序的加密信封”。0.1.3将处理改为两阶段：先验签解密，业务投影和游标
持久化成功后，再显式提交入站计数器。

安全状态格式由v1升级为v2。首次覆盖安装0.1.3时只清除旧版可能提前写入的入站计数器，
保留设备身份、工作区密钥、登录状态和待发送信封，因此不应先卸载或重新配对。新增回归
覆盖“第一次缓存写入失败、同一信封重试成功”，移动端31项测试及完整Release构建门禁通过。

## 10. 0.1.4数字房间编号兼容

0.1.3真机继续同步后暴露第二个协议边界：旧桌面Hub从SQLite快照发送数字类型的
`task_id`，而手机投影只接受字符串编号，因此显示“消息事件缺少消息或房间编号”。
0.1.4在手机端兼容安全整数类型的旧`task_id`/`room_id`并统一转为字符串；桌面Hub的
新投影也统一输出字符串`room_id`，不再发送`task_id`。

修复覆盖现有已加密排队信封，不需要清空Relay、撤销设备或重新配对。Relay 21项、移动端
31项、协议与桌面Relay 30项测试通过；完整484项Gradle任务和安装包安全门禁通过。

## 11. 从服务器发布应用内更新

0.1.5 需要先覆盖安装，之后可以检查较高版本更新。应用验签 Ed25519 清单，验证 APK 的
HTTPS 来源、大小、SHA-256、包名、版本与签名证书，然后唤起 Android 系统安装器，由用户确认。

1. 同步更新 `mobile/app.json` 的 `version` 和 `android.versionCode`，以及 `mobile/package.json` 和锁文件里的版本元数据。
2. 使用原测试签名运行构建脚本。发布前比对旧包和新包的签名证书指纹，并核对 `versionCode` 确实递增。
3. 由有权的运维人员在发布主机使用 `tools/publish_android_update.sh <apk> <HTTPS原点> "<更新说明>"`。Manifest 签名私钥留在发布主机，与 APK 签名密钥分别管理。
4. 脚本依次发布 APK、`latest.json.sig` 和 `latest.json`。从客户端网络复验清单签名和 APK 哈希，再用旧版实机验证系统安装确认及账号、配对和数据保留。

服务端更新入口位于 Relay 原点下的 `/releases/android/`。GitHub Release 下载与应用内更新通道独立。
0.1.5 到更高版本的完整真机覆盖升级仍待验证。
