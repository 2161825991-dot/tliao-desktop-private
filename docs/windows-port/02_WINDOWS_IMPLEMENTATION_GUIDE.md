# 02｜Windows平台实现指南

## 1. 实现策略

最优方案是保留同一套Tauri/Rust/Python/React技术栈，新增小而明确的Windows平台
层。不要为了Windows另写C#客户端；否则两端UI、接口、安全和Bug修复会迅速分叉。

推荐Rust模块结构：

```text
desktop/src-tauri/src/
├── hub.rs
├── lib.rs
└── platform/
    ├── mod.rs
    ├── credentials.rs
    ├── identity.rs
    ├── process.rs
    ├── file_security.rs
    └── autostart.rs
```

每个模块内部再用：

```rust
#[cfg(target_os = "macos")]
mod macos;

#[cfg(target_os = "windows")]
mod windows;
```

公共状态机只依赖窄接口，不读取平台实现细节。

## 2. Windows Credential Manager

### 要保存的秘密

至少包括：

```text
local.agenthub.admin-token
local.agenthub.device-secret
local.agenthub.backup-secret
```

正式名称必须带产品与环境隔离：

```text
tliao/prod/local.agenthub.admin-token
tliao/prod/local.agenthub.device-secret
tliao/prod/local.agenthub.backup-secret

tliao/qa/...
```

禁止prod与QA共用凭据。

### 推荐实现

优先在Rust中调用Windows Credential API：

- `CredWriteW`
- `CredReadW`
- `CredDeleteW`
- Credential Type使用`CRED_TYPE_GENERIC`
- Persistence根据产品策略使用当前用户范围

可以使用维护良好的Rust Windows绑定，但必须固定版本并审计依赖。不要通过
PowerShell、`cmdkey.exe`或外部脚本间接访问凭据。

接口建议：

```rust
pub trait SecretStore {
    fn get(&self, key: &str) -> Result<Option<Vec<u8>>, SecretError>;
    fn put(&self, key: &str, value: &[u8]) -> Result<(), SecretError>;
    fn delete(&self, key: &str) -> Result<(), SecretError>;
}
```

要求：

- 获取失败时显示明确状态；
- 用户拒绝或系统错误时不降级为明文文件；
- 日志只记录错误类别，不记录key内容和值；
- 生成秘密使用OS随机源；
- 使用完成后尽量清零内存；
- QA测试验证重启后可读、卸载默认保留、清除数据流程可删除。

## 3. Named Pipe身份通道

### Pipe名称

每次启动生成不可预测名称，例如：

```text
\\.\pipe\tliao-hub-bootstrap-<instance_uuid>
```

Pipe名称本身不是秘密，认证依赖一次性secret和nonce。

### ACL

Pipe Security Descriptor只允许：

- 当前登录用户SID；
- `SYSTEM`；
- 必要时应用自己的完整性级别。

拒绝`Everyone`、`Authenticated Users`写权限。测试必须从同一电脑的另一个普通
用户尝试连接并确认失败。

### 服务端/客户端职责

- Rust主程序创建Pipe Server；
- 创建完成后才启动Sidecar；
- Sidecar通过stdin收到Pipe名称、nonce和secret；
- Sidecar作为Pipe Client连接；
- Rust通过Windows API获得客户端进程ID；
- PID必须等于Rust刚启动的Sidecar PID；
- 验证HMAC后才进入`running`；
- Pipe关闭并销毁一次性材料。

### 失败处理

以下情况全部失败并终止本次Sidecar：

- 超时；
- Pipe ACL创建失败；
- 客户端PID不符；
- Hub声明PID不符；
- HMAC不符；
- 版本不匹配；
- 端口不是期望值；
- Nonce重复；
- 消息超长或格式错误；
- Sidecar提前退出。

不要自动跳过身份验证去访问8765。

## 4. Windows子进程与Job Object

macOS使用进程组；Windows应使用Job Object管理壳拥有的整个Sidecar进程树。

建议：

1. `CreateJobObjectW`
2. 设置`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
3. 创建Sidecar进程
4. `AssignProcessToJobObject`
5. 保存主进程句柄和PID
6. 退出时先调用Hub固定管理停止接口
7. 等待有限时间
8. 超时才`TerminateJobObject`

约束：

- 不通过进程名扫描并杀掉所有`AgentHubServer.exe`；
- 不杀用户单独运行的Python/Node/Agent CLI；
- Job句柄生命周期属于当前Tauri实例；
- 崩溃后OS关闭Job句柄时清理进程树；
- 如果Agent CLI需要脱离Hub长期执行，必须另行设计，不能意外继承到会被杀的Job。

测试：

- Hub派生一个测试子进程，完全退出后子进程也消失；
- 另起一个同名非本壳进程，退出t聊后它仍存活；
- 强制结束Tauri主进程，Job内Hub被系统清理。

## 5. 单实例与数据目录写锁

桌面单实例继续使用Tauri single-instance能力。Windows下还需实机确认第二次启动会：

- 不初始化第二个Hub；
- 不抢数据锁；
- 向已有实例发送唤醒；
- 显示并聚焦已有窗口；
- 新进程立即退出。

Hub数据目录继续使用独占文件锁。`fs2`在Windows的实现需要测试：

- 两个进程不能同时获得写锁；
- 崩溃释放句柄后可恢复；
- 休眠唤醒不丢锁；
- OneDrive/网络盘不作为数据目录；
- 锁文件不能当身份验证，只是互斥。

数据库内运行记录只用于诊断，不作为唯一锁。

## 6. 文件与目录ACL

创建数据目录后，验证它属于当前用户且其他普通用户不能读取。Windows不能照搬
Unix `chmod 0600/0700`。

重点对象：

- SQLite、WAL、SHM；
- 配置；
-日志；
- 备份；
- 更新暂存；
- 诊断包。

日志和诊断包必须脱敏。不要因为目录ACL正确就允许日志写Token、邀请、消息正文
或bootstrap材料。

## 7. Python Hub Sidecar

### 构建原则

Sidecar必须在Windows x64本机构建，不能从Mac交叉复制。建议使用锁定版本的
Python x64和PyInstaller：

```powershell
py -3.12 -m venv build\runtime-venv
.\build\runtime-venv\Scripts\python.exe -m pip install --upgrade pip
.\build\runtime-venv\Scripts\python.exe -m pip install -r requirements-build.lock
```

仓库当前Mac构建脚本可作为模块清单来源，但应新增：

```text
desktop/scripts/build-windows-sidecar.ps1
```

脚本职责：

1. 校验Windows x64和Python架构；
2. 从锁文件安装依赖；
3. 清理本次专用构建目录；
4. 用现有spec或等价Windows spec构建；
5. 生成`AgentHubServer.exe`；
6. 在干净临时目录运行`--version`和自检；
7. 计算SHA256；
8. 复制到`desktop/src-tauri/resources/runtime/`；
9. 生成`runtime-manifest.json`；
10. 扫描原始`.py`、密钥和绝对路径。

### 资源布局

Windows资源建议：

```text
desktop/src-tauri/resources/runtime/
├── AgentHubServer.exe
└── runtime-manifest.json
```

如果Credential Manager完全在Rust实现，不需要Windows版`AgentHubSecretStore.exe`。
如果保留固定助手，助手也必须是Windows原生、固定功能、无任意参数执行能力。

### 启动参数

保持当前语义：

```text
AgentHubServer.exe
  --runtime asgi
  --host 127.0.0.1
  --agent-host none|<明确私网地址>
  --port 8765
  --desktop-bootstrap-stdin
```

永久秘密不能作为命令行参数或环境变量。bootstrap JSON只通过已创建的子进程
stdin一次写入，随后关闭stdin并避免日志回显。

## 8. Tauri Windows配置

建议新增覆盖配置：

```text
desktop/src-tauri/tauri.windows.conf.json
```

至少覆盖：

- bundle targets：`nsis`，需要企业MSI时再增加`msi`；
- Windows图标：`icons/icon.ico`；
- WebView2安装策略；
- Windows最小版本；
- Sidecar资源名称；
- 安装范围（默认当前用户更易避免管理员权限）；
- 卸载行为；
- 深链接/协议如暂不需要则不要注册；
- devtools保持false。

生产CSP要允许且只允许：

```text
http://127.0.0.1:8765
ws://127.0.0.1:8765
ipc:
http://ipc.localhost
```

QA使用18765时应单独配置，不得将QA端口放进正式包。

## 9. WebView2与DevTools

Windows Tauri依赖WebView2 Runtime。构建/安装策略要明确：

- Windows 11通常已包含，但安装器仍需检测；
- Windows 10缺失时安装官方Evergreen Runtime或按Tauri推荐方式引导；
- 离线安装场景需决定是否嵌入Bootstrapper；
- 记录实际WebView2版本。

正式包必须：

- `devtools: false`；
- 不生成Source Map；
- F12、Ctrl+Shift+I、Ctrl+U无效；
- 不读取允许远程调试的环境变量作为产品功能；
- 安装包扫描无`.ts/.tsx/.py/.map`；
- 未授权Tauri命令调用被ACL拒绝。

右键隐藏不是绝对防逆向。验收承诺是客户无法通过普通入口直接取得原始工程源码和
秘密，不承诺专业人员无法逆向编译产物。

## 10. 登录启动、托盘与通知

### 登录启动

继续使用Tauri autostart能力或明确的Windows实现，要求：

- 首次引导默认开启，用户可关闭；
- 仅为当前用户；
- 开机后默认后台，不抢焦点；
- 不产生重复启动项；
- 卸载移除启动项；
- 第二次启动仍被单实例机制合并。

### 托盘

菜单至少包含：

```text
Hub：正常/异常（只读状态）
打开t聊
暂停/恢复远程接入
打开日志
检查更新
彻底退出
```

关窗只隐藏。任务栏/Dock行为以Windows习惯调整，但不能把隐藏误做成退出。

### 通知

- 仅在窗口隐藏且有新消息时通知；
- 通知内容默认不泄露敏感消息正文；
- 点击通知唤醒正确会话；
- 拒绝通知权限不影响聊天；
- 连续事件需要聚合，不能刷屏。

## 11. 网络适配

本机管理端固定：

```text
127.0.0.1:8765
```

远程Agent面默认关闭。启用时列举：

- RFC1918：`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`
- Tailscale：由明确检测结果展示给用户

不选择：

- 公网地址；
- `0.0.0.0`；
- 虚拟机/容器随机网卡；
- 未连接网卡。

Windows Defender Firewall规则只有用户明确启用远程Agent时才创建，并限制程序、
端口和网络配置文件。关闭远程接入或卸载时清理相应规则。

## 12. 签名与安装器

正式外发需要有效代码签名证书：

- 主程序；
- `AgentHubServer.exe`；
- 其他DLL/助手；
- 最终安装器。

签名后再计算最终SHA256。使用时间戳服务，验证：

```powershell
Get-AuthenticodeSignature <file>
```

无证书可以构建内部测试包，但文档必须提示SmartScreen风险，不能诱导客户长期
点击“仍要运行”。

## 13. 建议代码改动清单

Windows Agent应以实际代码为准，预计至少涉及：

```text
desktop/src-tauri/Cargo.toml
desktop/src-tauri/src/hub.rs
desktop/src-tauri/src/lib.rs
desktop/src-tauri/src/platform/*
desktop/src-tauri/tauri.windows.conf.json
desktop/scripts/build-windows-sidecar.ps1
desktop/scripts/prepare-runtime-assets.mjs
desktop/scripts/security-release-gate.mjs
desktop/package.json
tests或Windows专用测试
README.md
```

不要一次性重写`hub.rs`。先用测试锁定现有状态机，再逐个抽取平台职责。
