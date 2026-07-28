# t聊 Windows x64 复现资料

本目录是把当前 macOS ARM64 的 t聊桌面壳复现到 Windows 10/11 x64 的完整工程
交接包。它不是概念方案，而是面向执行 Agent 的实现约束、步骤、接口和验收标准。

## 阅读顺序

1. `00_READ_THIS_FIRST.md`：先读，包含任务边界、现状和交付物。
2. `01_ARCHITECTURE_AND_DATA_FLOW.md`：理解进程、数据和通信边界。
3. `02_WINDOWS_IMPLEMENTATION_GUIDE.md`：逐项实现 Windows 平台能力。
4. `03_BUILD_RUN_PACKAGE_AND_USE.md`：开发、构建、安装和使用。
5. `04_API_SECURITY_AND_STORAGE_CONTRACT.md`：不可擅自改变的接口与安全契约。
6. `05_TEST_ACCEPTANCE_AND_RELEASE.md`：测试矩阵与发布门禁。
7. `WINDOWS_AGENT_HANDOFF.md`：一份可整体复制给 Windows Agent 的执行说明。

## 当前版本事实

- 桌面版本：`0.1.2`
- Hub 版本：`2.0.0`
- 已可构建平台：macOS ARM64
- Windows 目标：Windows 10/11 x64
- Windows 状态：尚未完成原生 Sidecar、Credential Manager、Named Pipe 和安装包
- GitHub 仓库：私有，不允许改为公开
- 当前 Windows 任务性质：从共享源码复现，不是从 Mac 二进制转换

## 一句话原则

共享业务代码，替换平台适配层；不要在 Windows 另写一套聊天产品，也不要让
React、Connector 或 Python Hub承担操作系统密钥和进程管理职责。
