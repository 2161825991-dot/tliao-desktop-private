# t聊 Android 公网真机聊天联调手册

更新时间：2026-08-31

本手册用于内部测试包完成“Android手机（移动数据）→ 公网Relay → Mac桌面Hub →
真实Agent → 手机”的闭环。它不是商店发布说明。

## 1. 固定测试输入

```text
公网Relay：https://tliao.103-185-249-133.sslip.io
Android包：artifacts/mobile/0.1.0-internal/tliao-android-0.1.0-internal-arm64.apk
APK SHA-256：5401678f77ea381fa6143ae1adeffbd43e452d86d28b31b84b141aed23125c60
macOS包：desktop/src-tauri/target/release/bundle/dmg/t聊_0.1.3_aarch64.dmg
DMG SHA-256：cd073a666a6981901ce5511d361a2ae27edbf2268a5d81706ea82c33d712b569
```

两个包目前都是内部签名：Android使用测试证书，macOS使用本地固定身份签名且未公证。
它们只能用于受控联调，不能作为客户正式包或应用商店包。

## 2. 联调前检查

1. 从任意外网访问Relay健康接口，`/healthz`与`/readyz`都必须返回`ok: true`。
2. 完全退出旧版t聊后安装0.1.3，避免两个版本争抢同一数据目录和8765端口。
3. 打开桌面t聊，确认本地服务显示“运行中”和“已认证”；确认至少一个真实Agent在线。
4. Android手机核对APK哈希后安装。若旧测试包签名不同，先卸载旧包再安装。
5. 手机关闭Wi-Fi并使用4G/5G，确保测试的确经过公网Relay，而不是局域网直连。

## 3. 内部验证码

正式生产环境没有“显示验证码”或固定万能验证码。正式发信Provider接入前，内部测试
只能由有权限的服务器运维人员在Relay API容器内签发一次性验证码：

```bash
cd /srv/tliao/apps/tliao/relay
docker compose --env-file .env exec -T api python -c \
  'from app.main import code_store; print(code_store.issue("owner@tliao.internal", 600))'
```

验证码10分钟有效且消费一次后立即失效。不得截图、写入仓库、聊天记录、脚本、环境变量
或服务器日志。该命令只用于内部真机联调，不能替代SES/SMTP生产邮件服务。

## 4. 手机登录与配对

1. 手机登录页填写`owner@tliao.internal`和刚签发的一次性验证码。
2. 桌面t聊进入“设置 → 连接手机”，点击“连接新手机”。
3. 手机扫描桌面二维码；二维码必须显示相同Relay域名，且有效期未超过5分钟。
4. 手机和桌面显示同一个六位确认码后，在桌面点击确认。任一侧不同则取消并重新创建。
5. 桌面“已绑定手机”出现当前设备，手机首次Bootstrap完成后才进入会话列表。

## 5. 必测聊天闭环

1. 在手机创建一个会话并选择真实在线Agent。
2. 发送一条带唯一标记的测试消息；初始状态应为“等待电脑处理”。
3. 桌面应看到同一会话和消息，Agent只执行一次。
4. Agent回复后，手机无需回到局域网即可收到并解密正文。
5. 同一次发送快速连续点击50次，Hub数据库只能产生一条用户消息、一个对应事件和一组
   Agent投递；手机不能重复显示。
6. 手机断网5分钟后恢复、杀掉App后重开、重启桌面Hub，分别验证游标补拉不丢不重。
7. 在桌面撤销手机。手机下一次Bootstrap/Event请求必须收到撤销状态，删除工作区密钥和
   SQLCipher缓存，且不能继续接收新消息。

## 6. 通过标准

- 手机使用移动数据完成创建会话、发送、真实Agent回复和断线恢复。
- Relay数据库、API响应和日志扫描不到测试消息或Agent回复明文。
- 手机、Hub、Relay任一侧重试都不产生重复业务写入。
- 被撤销设备无法继续补拉、解密或发送命令。
- 桌面本地聊天在Relay断线时仍可正常使用。

只要未在真实Android设备上完成以上步骤，项目状态就必须保持“可真机联调”，不能写成
“手机远程聊天已验收”。iOS仍需独立的Xcode签名构建和真机验收。
