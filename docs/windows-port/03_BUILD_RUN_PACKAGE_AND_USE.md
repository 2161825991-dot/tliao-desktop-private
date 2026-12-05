# 03｜开发、构建、打包与使用

## 1. 推荐开发环境

目标机：

- Windows 11 x64优先开发；
- Windows 10 x64用于兼容验收；
- 至少16GB内存；
- NTFS本地磁盘；
- 不在OneDrive同步目录构建或存放运行数据库。

安装：

1. Git for Windows
2. Visual Studio 2022 Build Tools
   - Desktop development with C++
   - MSVC x64工具链
   - Windows 10/11 SDK
3. Rustup stable `x86_64-pc-windows-msvc`
4. Node.js LTS x64
5. Python x64（以锁文件和PyInstaller兼容性为准）
6. WebView2 Runtime
7. 可选：Windows SDK中的签名工具

检查：

```powershell
git --version
rustc -Vv
cargo -V
node --version
npm --version
py -0p
```

必须确认Rust和Python都是x64，不要混用ARM64、32位Python或GNU Rust目标。

## 2. 获取源码

从 GitHub 主仓库克隆：

```powershell
git clone --branch windows/x64-shell --single-branch https://github.com/2161825991-dot/tliao-desktop-private.git
Set-Location tliao-desktop-private
git status --short --branch
```

提交前检查源码之外的本机资料。凭据、真实配置、数据库、日志和用户数据不得进入 Git 或安装包。
发布安装包前仍需执行源码和敏感信息扫描。

建议Git使用UTF-8，PowerShell脚本保持UTF-8 with BOM或经实际版本验证的UTF-8，
并遵守仓库`.gitattributes`。中文乱码不是把源文件转成ANSI的理由。

## 3. 基线测试

### Python

```powershell
py -3.12 -m venv build\runtime-venv
.\build\runtime-venv\Scripts\python.exe -m pip install --require-hashes -r requirements-build-windows.lock
.\build\runtime-venv\Scripts\python.exe -m unittest discover -s tests -q
```

如果锁文件指定的Python版本不同，使用锁文件支持版本并在报告中记录。不要为了让
测试通过而随意升级依赖。

### React

```powershell
Set-Location desktop
npm ci
npm test -- --run
npm run build
Set-Location ..
```

### Rust

```powershell
cargo test --manifest-path desktop\src-tauri\Cargo.toml --features qa
cargo check --manifest-path desktop\src-tauri\Cargo.toml
```

先保存失败输出，再开始改代码。

## 4. Windows Sidecar构建

新增Windows构建脚本后，目标调用形式应简洁且可重复：

```powershell
pwsh -File .\desktop\scripts\build-windows-sidecar.ps1
```

构建完成必须得到：

```text
desktop\src-tauri\resources\runtime\AgentHubServer.exe
desktop\src-tauri\resources\runtime\runtime-manifest.json
```

验证：

```powershell
Get-FileHash .\desktop\src-tauri\resources\runtime\AgentHubServer.exe -Algorithm SHA256
```

不要直接双击正式Sidecar让它用默认配置长期运行。开发自检应使用临时数据目录、
QA端口和合成凭据。

## 5. 开发运行

生产配置端口是8765。日常开发应尽量使用QA配置和独立端口18765，避免碰正式数据。

建议提供Windows QA命令：

```powershell
Set-Location desktop
npm run desktop:build:qa
```

如果需要热开发：

```powershell
npm run desktop:dev
```

但必须确认开发配置与生产配置隔离：

| 项目 | 正式 | QA/开发 |
| --- | --- | --- |
| App名 | t聊 | t聊 QA |
| Bundle ID | com.tliao.desktop | com.tliao.desktop.qa |
| 端口 | 8765 | 18765 |
| 数据目录 | t聊 | t聊 QA |
| Credential前缀 | prod | qa |
| 日志 | 独立 | 独立 |

禁止拿正式用户SQLite执行破坏性测试。

## 6. 构建安装包

完成Windows配置后：

```powershell
Set-Location desktop
npm ci
npm run prepare:runtime
npm run build
npx tauri build --config src-tauri\tauri.windows.conf.json --bundles nsis
```

需要MSI时：

```powershell
npx tauri build --config src-tauri\tauri.windows.conf.json --bundles msi
```

实际产物目录以Tauri输出为准，通常位于：

```text
desktop\src-tauri\target\release\bundle\nsis\
desktop\src-tauri\target\release\bundle\msi\
```

发布前不要手工拖文件修改已签名安装包。

## 7. 安装包构建顺序

建议固定流水线：

```text
锁定Git commit
  ↓
Python/React/Rust测试
  ↓
构建AgentHubServer.exe
  ↓
扫描Sidecar
  ↓
构建React生产资源
  ↓
构建Tauri主程序
  ↓
签名Sidecar和DLL
  ↓
打包NSIS/MSI
  ↓
签名安装器并时间戳
  ↓
静态安全门禁
  ↓
干净Windows安装测试
  ↓
计算SHA256
  ↓
生成manifest、SBOM和报告
```

一旦文件签名，任何修改都会让签名失效。

## 8. 首次使用流程

普通用户安装后：

1. 启动`t聊`。
2. 首次引导初始化Hub数据目录。
3. 系统在Credential Manager创建本机秘密。
4. 用户选择是否登录自动启动，默认开启但可关闭。
5. 远程Agent接入默认关闭。
6. 状态页显示“本地服务正常”后进入会话。
7. 用户从Agent页创建邀请时，应用才提示开启远程Agent接入。
8. 选择具体私网/Tailscale地址，不允许公网和`0.0.0.0`。
9. 将邀请交给远端Agent Connector。
10. 审批后开始聊天。

用户不需要安装Python、Node、Rust，也不需要打开PowerShell。

## 9. 日常使用

- 点右上角或窗口关闭按钮：仅隐藏，后台继续；
- 点托盘图标：重新打开；
- 在设置中可开关登录启动；
- 在托盘或设置中暂停远程接入；
- “打开日志”只打开固定日志目录；
- “导出诊断”生成脱敏报告；
- “彻底退出”才停止Hub；
- 重启电脑后，登录启动只产生一个实例。

## 10. 添加Agent

1. 打开“Agent”页；
2. 选择OpenClaw、Codex、Claude Code或Hermes；
3. 创建邀请；
4. 检查界面显示的Hub实际地址；
5. 把邀请交给远端Agent；
6. 等待连接器注册；
7. 审批；
8. 检查最近心跳、Connector版本和最终`hub_urls`；
9. 创建会话并发送测试消息。

Codex额外验收：

- 首次消息记录`thread_id`；
- t聊、Hub或Connector重启后能resume；
- 相同`client_message_id`不会重复执行；
- 修改Agent名称不改变Agent ID、凭据和thread绑定。

## 11. 升级与回滚

当前正式更新源尚未完成，因此Windows第一版如果没有签名更新系统，只能手工受控
升级。不要在UI中显示虚假的“已支持自动更新”。

完整升级流程：

```text
校验签名Manifest
  ↓
下载并校验SHA256
  ↓
Hub进入maintenance
  ↓
停止业务写入
  ↓
SQLite Backup API一致性备份
  ↓
停止Hub
  ↓
安装/原子替换应用
  ↓
启动Hub并检查schema
  ↓
健康与版本检查
  ├─ 成功：提交更新
  └─ 失败：恢复旧应用和数据库备份
```

禁止在WAL运行且Hub未维护时直接复制`.db`文件作为唯一备份。

## 12. 卸载

普通卸载：

- 删除程序文件；
- 删除登录启动项；
- 删除应用创建的防火墙规则；
- 停止并移除运行实例；
- 默认保留`%LOCALAPPDATA%\t聊`数据和Credential。

“删除全部数据”必须在应用内：

1. 明确提示会删除消息、Agent关系、密钥和备份；
2. 二次确认；
3. 停止Hub；
4. 删除Credential；
5. 删除数据目录；
6. 留下不含秘密的完成结果。

安装器卸载页不要用一个默认勾选项静默删除数据。

## 13. 常见故障

### 状态一直“启动中”

检查：

- Sidecar是否存在且为x64 PE；
- runtime manifest hash是否一致；
- Credential Manager是否可读；
- Named Pipe ACL/PID/HMAC；
- 8765是否被占用；
- 日志是否只显示脱敏错误。

不要直接关闭身份验证。

### 8765被占用

```powershell
Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue
```

查清PID。t聊不能信任未知进程，也不能杀掉未知进程；应提示用户处理。

### Windows Defender拦截

- 核对文件SHA256；
- 核对Authenticode；
- 保存Defender检测名和证据；
- 排查PyInstaller误报；
- 不要求客户永久关闭杀毒软件；
- 通过签名、依赖收敛和官方误报渠道处理。

### 中文乱码

- 源码统一UTF-8；
- PowerShell脚本明确编码；
- JSON读写UTF-8；
- Python使用UTF-8模式或显式encoding；
- 不把UTF-8源文件批量转ANSI；
- 日志输出和控制台代码页问题只在控制台层解决。

### 无法连接远端Agent

依次确认：

1. 远程Agent面已由用户开启；
2. 选择的是Windows真实私网/Tailscale地址；
3. 防火墙规则存在且作用于正确网络配置文件；
4. 邀请URL的scheme、host、port完整；
5. Connector最终`hub_urls`不是`127.0.0.1`；
6. Connector启动日志打印的是脱敏后的最终地址；
7. `/healthz`从Agent电脑可达；
8. 时钟偏差不超过签名允许范围；
9. 设备密钥、Nonce和签名验证通过。
