# DocScan-Swift 更新路线：单一完整包

## 1. 调研结论

全仓检索 `updater` / `check-update` / `增量` / `shell-update` 均只有业务词命中，无 Tauri updater 插件、无 pubkey/endpoints、无第二套 Release 资产或 workflow。此前并不存在“两条路线”，因此没有死配置需要删除；本次是**补齐唯一完整包路线**。

## 2. 契约

- 官网下载与客户端「检查更新」使用同一个资产：`DocScan-Swift-Setup-v<version>.exe`（NSIS 完整包 + 多卷数据分卷）。
- 客户端检查更新只认精确资产名，**不回退增量 zip**；同时读取 `SHA256SUMS` 校验下载包。
- 七步链路：检测 → 提示 → 用户点击授权 → 下载完整包 + SHA256 → 应用退出 → `/S /RELAUNCH` 静默安装 → 安装器自动重启应用。
- 自写 NSIS 不认 Tauri 官方 `/ARGS`：`updater.rs::installer_args()` 传 `["/S", "/RELAUNCH"]`，NSIS 安装段用 `${StrStrAdv}` 检测 `$CMDLINE` 并在 `WriteUninstaller` 后 `Exec` 主程序。
- 事件：安装器启动前发 `update-installing`，前端提示“即将关闭，装完自动重启”；旧 `update-done` 不存在，不做兼容。

## 3. 实测与验收

- L1 静态契约：`tests/test_update_contract.py` 钉住 Rust 参数、NSIS 检测、前端监听、资产模板与“无增量回退”。
- L2 最小 NSIS 探针：独立临时目录编译 `/S /RELAUNCH` 探针，断言标记文件生成；不触碰用户安装实例。
- L3 CI：`verify-relaunch.yml` 在干净 runner 上从 Release 取完整包，静默安装后断言进程自动出现、注册表版本正确、端口文件健康端点就绪。

## 4. 边界与假设

- 当前仓库**没有 git remote**；更新器 API 常量按产品归属写为 `ReSerendipity/DocScan-Swift`。正式发版前需确认仓库所有者；若改名必须同步该常量（参见 Agent-Knowledge 的仓库改名坑）。
- Release 资产默认不动；历史资产不删除，除非用户明确授权。
- 新用户是“全新安装”；老用户重复运行安装包才是“覆盖安装”，覆盖安装保留 `%LOCALAPPDATA%\DocScan-Swift` 用户数据。
- 本轮只 commit 不 push；不创建 Release、不抬版本位。
