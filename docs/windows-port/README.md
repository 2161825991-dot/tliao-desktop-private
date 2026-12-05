# t聊 Windows x64 复现资料

本目录是把当前 macOS ARM64 的 t聊桌面壳复现到 Windows 10/11 x64 的完整工程
交接包。它不是概念方案，而是面向执行 Agent 的实现约束、步骤、接口和验收标准。

## 阅读顺序

Hub 和 Agent 都在同一台 Windows 时，直接从 [Windows 单机配置与验收](https://github.com/2161825991-dot/tliao-desktop-private/blob/windows/x64-shell/docs/windows-port/WINDOWS_LOCAL_SETUP.md) 开始。该分支包含本机邀请与 Windows 构建源码，Windows 安装包待原生验收。

1. [执行入口](00_READ_THIS_FIRST.md)说明任务边界、现状和交付物。
2. [架构与数据流](01_ARCHITECTURE_AND_DATA_FLOW.md)说明进程和通信边界。
3. [平台实现](02_WINDOWS_IMPLEMENTATION_GUIDE.md)列出 Windows 适配步骤。
4. [开发与打包](03_BUILD_RUN_PACKAGE_AND_USE.md)说明构建、安装和使用。
5. [API、安全与存储](04_API_SECURITY_AND_STORAGE_CONTRACT.md)定义共享契约。
6. [验收与发布](05_TEST_ACCEPTANCE_AND_RELEASE.md)提供测试矩阵与门禁。
7. [Agent 交接稿](WINDOWS_AGENT_HANDOFF.md)可供接手 Agent 通读。

## 当前版本事实

- 当前桌面源码基线：`0.1.4`。历史移植材料中的 `0.1.2` 是起始参考版本。以[当前版本基线](../README.md#当前基线)为准。
- Hub 版本：`2.0.0`
- 已可构建平台：macOS ARM64
- Windows 目标：Windows 10/11 x64
- Windows 状态：尚未完成原生 Sidecar、Credential Manager、Named Pipe 和安装包
- GitHub `main` 为共享源码基线，私有配置和真实用户数据只保留在本机。
- 当前 Windows 任务性质：从共享源码复现，不是从 Mac 二进制转换

如果手上已经有 Windows Agent，要连到运行中的 Mac Hub，请用[Windows 接入检查](../../GITHUB_DISTRIBUTION.md#windows-接入检查)。

## 一句话原则

共享业务代码，替换平台适配层；不要在 Windows 另写一套聊天产品，也不要让
React、Connector 或 Python Hub承担操作系统密钥和进程管理职责。
