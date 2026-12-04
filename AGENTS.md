# t聊 Agent 工作入口

1. 先读 [版本、验收与文档导航](docs/README.md)。按当前任务阅读对应平台或协议资料。
   处理用户报错时，从 [常见故障与处理](docs/TROUBLESHOOTING.md) 开始。报告发布状态时区分自动化、真机和正式上线。
2. 开工前查看 `git status --short --branch` 和 `git remote -v`。共享源码基线是本仓库的 GitHub `main`；核对安装包时比对对应 Release 的版本和 SHA-256。历史副本可能含用户数据库和本机密钥，禁止整目录上传。
3. 按模块验证。手机、Relay 或共享协议改动优先运行 `./tools/check_mobile_stack.sh`。桌面前端在 `desktop/` 运行 `npm test -- --run`；Rust 使用 `cargo test --manifest-path desktop/src-tauri/Cargo.toml --features qa`。依赖准备、打包和真机细节见 [文档总入口](docs/README.md)。
4. 对数据库、配对、更新和故障注入使用独立 QA 数据、端口和凭据。公网仓库只提交可公开的源码、样例、文档和脱敏证据，排除真实用户数据、日志、令牌、私钥、签名密钥及本地构建缓存。
5. 修改协议时检查手机、Relay、Hub 和测试向量。保留桌面管理面的本机访问、Relay 的密文边界、幂等编号与 HTTP 补拉。Android 覆盖升级需要相同包名、相同签名和递增的 `versionCode`。
6. 提交前运行 `git diff --check`，记录已跑的测试与仍待执行的真机或发布门禁。版本、安装或操作步骤变化时，更新对应专题文档及总入口。按项目约定将已验证的改动同步到本仓库的 GitHub。
