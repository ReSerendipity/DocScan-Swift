# DocScan-Swift 发版档案（RELEASE_PROFILE）

- 版本单一事实源：`docscan_swift/__init__.py` 的 `__version__`（当前 `0.1.0`），桌面壳三件套 `desktop/package.json` / `desktop/src-tauri/tauri.conf.json` / `desktop/src-tauri/Cargo.toml` 与之一致，由 `tests/test_desktop_version.py` 守护。
- 平台：Windows x64（Tauri v2 + WebView2 + 当前用户 NSIS 安装器）。
- 产品名：`DocScan-Swift`（安装显示名「DocScan-Swift 文档识别工作台」）。

## 1. 端口与启动入口

| 项 | 契约 |
| --- | --- |
| 默认开发端口 | `127.0.0.1:8765`（`python -m docscan_swift` / `DOCSCAN_PORT`） |
| 桌面壳端口 | 动态回环：壳用 `TcpListener::bind("127.0.0.1:0")` 预抓空闲端口，再以 `--host 127.0.0.1 --port N` 传给启动脚本；禁止固定端口 |
| 启动入口 | `desktop` 壳 → `app/scripts/desktop_launch.py` → `uvicorn.run(create_app(settings))` |
| 端口日志锚点 | `desktop_launch.py` 首行输出 `监听端口: N`，落 `logs/desktop_python_*.log` |
| 浏览器 | 壳不调用 `webbrowser.open`；WebView 即界面。启动脚本不得打开浏览器 |

## 2. 健康与就绪

- 健康端点：`GET /api/health`，HTTP 200 且 `status == "ok"` 即视为服务就绪（与是否具备权重无关）。
- 项目端点：`GET /api/models` 返回每个模型的 `readiness_status`（`READY` / `NOT_READY`）与 `readiness_detail`。
- 壳轮询：500ms 间隔、单次 3s 超时、总超时 300s（可用 `DOCSCAN_STARTUP_TIMEOUT_SECS` 覆盖，仅测试用）；服务就绪后查询 `/api/models`，记录缺失模型并导航主窗口到 `http://127.0.0.1:<port>/`。
- 缺权重：服务照常启动；页面按模型逐项显示 `NOT_READY`，桌面桥注入右下角 `NOT_READY · 模型未就绪` 提示条，提供「模型放置指南」与「打开模型目录」；不伪造推理结果。
- 轻档 LightOnOCR：只连接用户显式启动的回环 OpenAI 兼容服务；未启动时该项为 `NOT_READY`。

## 3. runtime 与模型边界

| 层 | 策略 |
| --- | --- |
| Python runtime | 打包 CPython 3.12（`C:\Python312` base + `.venv-real\Lib\site-packages` 覆盖），PaddlePaddle GPU 3.3.1（cu129）+ paddleocr 3.7.0 + paddlex 3.7.2，**不含 torch**；不重新下载或替换 wheel |
| 代码 | 仅归档 git 跟踪代码（`git archive HEAD`） + 指定 runtime；排除 `.venv-real`、`.venv`、`data`、`models`、`output`、`reports`、`results`、缓存、日志 |
| 模型权重 | `models/PaddleOCR-VL-1.6`、`models/PP-DocLayoutV2` **不入库、不入包**；staging 内权重零命中 |
| 权重点 | 安装态 `%LOCALAPPDATA%\DocScan-Swift\models\{PaddleOCR-VL-1.6,PP-DocLayoutV2}`；壳注入 `DOCSCAN_MODELS_DIR`，启动脚本映射为 `DOCSCAN_PADDLE_VLM_DIR` / `DOCSCAN_PADDLE_LAYOUT_DIR`（外部显式设置优先） |
| 用户数据 | `DOCSCAN_DATA_DIR=%LOCALAPPDATA%\DocScan-Swift\data`；壳日志 `%LOCALAPPDATA%\DocScan-Swift\logs`；均不写安装目录 |
| 开发态 | runtime 回退 `.venv-real` → `.venv`；模型目录回退 `<repo>\models`；数据回退 `<repo>\data` |

放置指南：`docs/MODEL_SETUP_GUIDE.md`（安装态路径与就位判据）、`docs/MODELS.md`（官方下载地址、许可、显存口径）；安装后随包在 `app/docs/`。

## 4. staging / 安装 / 卸载契约

### staging（`scripts/assemble_desktop_staging.ps1`）

```
<staging>/
├─ DocScan-Swift.exe           # cargo build --release 产物（仅冒烟/打包用，不入数据卷）
└─ app/                        # 应用根（数据卷内容）
   ├─ scripts/desktop_launch.py
   ├─ docscan_swift/ docs/
   ├─ runtime/python.exe ...   # 指定 runtime
   └─ requirements.txt README.md LICENSE NOTICE pyproject.toml ...
```

- staging 根即「安装根」：壳的 `resolve_app_dir()` 认 `<exe_dir>\app\scripts\desktop_launch.py`；`ROOT = docscan_swift/../..` 即 `app/`。
- 归档命令：Windows `System32\tar.exe` 解 `git archive` 的 tar。
- 禁止归档：`models/`、`data/`、`output/`、`reports/`、`results/`、`.venv*`、`__pycache__`、权重文件、日志、`.git`。

### 安装（`scripts/installer/setup.nsi`）

- MUI2、`RequestExecutionLevel user`、`InstallDir "$LOCALAPPDATA\Programs\DocScan-Swift"`，无需管理员。
- 数据卷为多卷形态，安装器从 `$EXEDIR\DocScan-Swift-Data.7z.001` 读取并调用随包 `7z.exe` + `7z.dll` 解压到 `$INSTDIR`；Setup 与全部分卷必须同目录分发。
- 快捷方式：桌面 + 开始菜单；卸载信息写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\DocScan-Swift`（DisplayName/DisplayVersion/UninstallString/EstimatedSize）。
- 安装时创建 `%LOCALAPPDATA%\DocScan-Swift\{models\PaddleOCR-VL-1.6,models\PP-DocLayoutV2,data,logs}`，覆盖安装不清理。
- 所有 MessageBox 均有 `IfSilent` 守卫：`/S` 静默安装不弹窗、不挂起。

### 卸载

- 静默 `/S`：默认**保留**用户数据（模型/数据/日志），只删程序目录与快捷方式/注册表。
- 交互卸载：询问「是否保留用户数据」，默认保留；选择删除才移除 `%LOCALAPPDATA%\DocScan-Swift`。绝不静默删模型。

## 5. CLI 与更新路线（R6 增补）

- 全局命令 `docscan`：安装器把 `$INSTDIR\docscan.cmd` 注册到 HKCU `Environment\Path`，卸载时精确移除；shim 调 `<InstallDir>\app\runtime\python.exe <InstallDir>\app\docscan_swift\cli.py`。
- 端口文件：服务启动写 `<data_dir>/.server_port`（纯数字），退出清理；CLI 探测 `/api/health` 后才使用，2 秒短超时。
- CLI 子命令：`inspect / tasks / pages / download / models / model / engines / batch / serve / system`；退出码 0/1/2/3，JSON 输出为 `Result` 信封。
- 更新：完整资产集 `DocScan-Swift-Setup-v<version>.exe` + `DocScan-Swift-Data.7z.001..NNN` + `SHA256SUMS` 全部下载并逐文件校验后，以 `/S /RELAUNCH` 补自更新第 7 步；不做增量回退。详见 `docs/UPDATE_ROUTE.md`。

## 6. 产物

| 文件 | 说明 |
| --- | --- |
| `DocScan-Swift-Setup-v<version>.exe` | NSIS 当前用户安装器（不内嵌数据卷） |
| `DocScan-Swift-Data.7z.001..NNN` | 数据卷（`app/` 全量，单卷 ≤1900MB） |
| `SHA256SUMS` | 覆盖 Setup 与全部分卷（LF 行尾） |
| `upload-list.json` | 待上传清单（文件名/字节/SHA256） |

构建根：`D:/R5Build/DocScan-Swift/`（`cargo-target`、`runtime`、`staging`、`dist`、`tmp` 全在 D 盘）。
