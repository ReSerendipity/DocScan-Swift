# DocScan-Swift 更新路线：单一完整资产集

## 1. 调研结论

全仓检索 `updater` / `check-update` / `增量` / `shell-update` 均只有业务词命中，无 Tauri updater 插件、无 pubkey/endpoints、无第二套 Release 资产或 workflow。此前并不存在“两条路线”，因此没有死配置需要删除；本次是**补齐唯一完整资产集路线**（Setup + 数据分卷 + 清单必须成套下载校验）。

## 2. 契约

- 官网下载与客户端「检查更新」使用同一套完整资产：`DocScan-Swift-Setup-v<version>.exe` + `DocScan-Swift-Data.7z.001..NNN` + `SHA256SUMS`。
- 客户端检查更新只认精确资产名，**不回退增量 zip 或任意 exe**；缺 Setup、缺 `.001`、卷号不连续、缺清单均明确失败。
- 全部资产下载到同一版本目录 `%LOCALAPPDATA%\DocScan-Swift\updates\<version>`（NSIS 只从 `$EXEDIR` 找 `DocScan-Swift-Data.7z.001`，Setup 与全部分卷必须同目录）。`.part` 落盘成功后原子改名；大分卷流式写入，不整体读入内存。
- 安装入口不信任前端回传的列表：`resolve_assets` 与 `download_and_install` 共用 `validate_assets`，重新校验唯一 Setup、`.001..NNN` 连续、唯一 `SHA256SUMS`，并拒绝未知文件名与 http/file 下载源（`file://` 只出现在下载层单测）。
- 下载后按 `SHA256SUMS` 逐文件校验 Setup 与全部分卷：清单缺项、哈希不符、清单多列都失败，绝不启动安装器。
- 七步链路：检测 → 提示 → 用户点击授权 → 下载完整资产集 + 逐文件 SHA256 → 应用退出 → `/S /RELAUNCH` 静默安装 → 安装器自动重启应用。
- 自写 NSIS 不认 Tauri 官方 `/ARGS`：`updater.rs::installer_args()` 传 `["/S", "/RELAUNCH"]`，NSIS 安装段用 `${StrStrAdv}` 检测 `$CMDLINE` 并在 `WriteUninstaller` 后 `Exec` 主程序。
- 事件：安装器启动前先发完 `update-progress`（每个文件一次）与 `update-installing`，前端提示“即将关闭，装完自动重启”；旧 `update-done` 不存在，不做兼容。

## 3. 实测与验收

- L1 静态契约：`tests/test_update_contract.py` 钉住 Rust 参数、NSIS 检测、前端监听、资产模板/分卷前缀/原子改名与“无增量回退”。
- L1.5 Rust 单测：fake Release JSON 与临时文件，不访问网络——完整集接受且顺序为 Setup → 001..NNN → SHA256SUMS；缺 Setup、缺 `.001`、卷号断号、缺清单、哈希不符、清单缺项/多列均拒绝；安装入口对篡改列表同样拒绝缺卷、未知文件、http/file 地址与重复 Setup/清单；安装器参数恒为 `/S /RELAUNCH`。
- L2 最小 NSIS 探针：独立临时目录编译 `/S /RELAUNCH` 探针，断言标记文件生成；不触碰用户安装实例。
- L3 CI：`verify-relaunch.yml` 在干净 runner 上从 Release 取 Setup + 全部分卷 + `SHA256SUMS`，断言分卷 001..NNN 连续、逐文件 SHA256 全部匹配，再 `/S /RELAUNCH` 实装，最后断言进程自动出现、注册表版本正确，并检查端口文件健康端点（失败降级为告警）。

## 4. 边界与假设

- 更新器 API 常量按产品归属写为 `ReSerendipity/DocScan-Swift`，与当前 remote `origin`（`https://github.com/ReSerendipity/DocScan-Swift.git`）一致；若改名必须同步该常量（参见 Agent-Knowledge 的仓库改名坑）。
- Release 资产默认不动；历史资产不删除，除非用户明确授权。
- 新用户是“全新安装”；老用户重复运行安装包才是“覆盖安装”，覆盖安装保留 `%LOCALAPPDATA%\DocScan-Swift` 用户数据。
- 本轮只 commit 不 push；不创建 Release、不抬版本位。
