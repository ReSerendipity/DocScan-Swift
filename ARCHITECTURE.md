# 架构 — DocScan-Swift

> 台账：`delivery=tool`、`lifecycle=active`（`governance/desired-state.json`）。

## 1. 定位

本地 OCR 与文档解析工作台，面向需要把 PNG/JPEG/PDF 转为保留阅读顺序、表格与页码结构的 Markdown/JSON 的个人用户。它不是云 OCR、通用网盘扫描工具或模型分发服务；无权重时只提供输入检查、页面预览和明确的 `NOT_READY`，不生成伪造识别文本。

## 2. 组件与依赖方向

```text
desktop/src-tauri（窗口、端口、Python 进程、更新）
  → scripts/desktop_launch.py
  → docscan_swift/__main__.py 或 docscan_swift/cli.py
  → docscan_swift/api.py / cli_service.py / cli_remote.py / batch.py
  → docscan_swift/tasks.py、documents.py、outputs.py
  → docscan_swift/adapters/{paddle,lighton}.py
  → 本地 PaddleOCR 运行时或显式配置的 LightOnOCR 回环服务
```

| 组件 | 目录/入口 | 职责 | 入库 |
|---|---|---|---|
| 领域与服务 | `docscan_swift/` | 配置、文档渲染、任务、输出、模型清单和回环 HTTP API | 是 |
| Web 工作台 | `docscan_swift/web/` | 无构建步骤的原生 JS/CSS 页面 | 是 |
| CLI 与批处理 | `docscan_swift/cli.py`、`batch.py`、`cli_remote.py` | 命令契约、常驻服务复用、持久批量清单与续跑 | 是 |
| 桌面壳 | `desktop/src-tauri/`、`desktop/src/` | 进程生命周期、端口、窗口、更新与系统集成，不实现 OCR | 是 |
| 打包/验收 | `scripts/`、`scripts/installer/` | staging、NSIS、真实模型与浏览器验收 | 是；本机模型/产物否 |
| 模型与运行数据 | `models/`、`data/`、`output/`、`results/` | 权重、任务元数据、页面和结果 | 否 |

上层可调用下层；`documents.py`/`outputs.py` 不依赖 HTTP 或 Tauri，适配器只接收文档与任务参数并返回结构化 OCR 结果。`config.py` 读环境变量，任务与批量模块可写 `data/`，模型目录只读。

## 3. 数据流

1. **输入**：`api.py` 的 `/api/inspect` 或 CLI 读取文件签名、校验大小/页数/像素；PDF 由 `documents.py` 用 pypdfium2 在本地逐页渲染，长页按配置重叠分段。
2. **处理**：`tasks.py` 串行维护排队、运行、取消、重试与超时；`adapters/paddle.py` 调用本地 PP-DocLayoutV2 与 PaddleOCR-VL，`adapters/lighton.py` 仅访问配置的回环 vLLM 兼容端点。
3. **输出/持久化**：`outputs.py` 归一化页码、分段、坐标和表格网格，写 Markdown/JSON；页面图片、任务快照和下载文件位于 `data/tasks/<id>/`。批量清单与结果由 `batch.py` 管理，API 的内存任务列表不等于跨进程持久恢复。

## 4. 外部依赖

| 依赖 | 用途 | 缺失或不可用时的行为 |
|---|---|---|
| Python、FastAPI/Uvicorn、Pillow、pypdfium2 | 应用、HTTP、图像与 PDF | 应用依赖缺失则无法启动；坏输入返回 4xx 错误 |
| PaddlePaddle/PaddleOCR 与两套模型目录 | complex 档版面检测和 VLM | 模型未配置/未就绪返回 `NOT_READY`，CLI 语义退出码 3；不自动下载 |
| LightOnOCR 服务 | 可选 light 档 | 仅允许回环地址；连接失败按未就绪/运行错误处理，不默认跨引擎回落 |
| Tauri/Rust/Node、NSIS、7-Zip | 桌面壳与 Windows 安装包 | 只影响构建；源码 Python 服务仍可独立运行 |

## 5. 边界与非目标

- 不做云 OCR、文档矫正、方向分类、通用聊天或自动模型下载，不承诺未测的手写体/古籍/复杂公式质量。
- 不把 `models/`、`data/`、`output/`、`results/`、虚拟环境、缓存和本机 `local/` 内容入库。
- 与 IDPhoto-Mini 等兄弟产品不共享模型、任务存储或运行时；仅复用治理模板和各自独立的桌面打包模式。
- 安装包不携带模型权重；桌面壳只管理进程，不解析文档内容。

## 6. 变更影响面

| 改什么 | 必须同步 | 由谁校验 |
|---|---|---|
| 模型 id、目录或许可 | `docscan_swift/models.json`、`config.py`、`docs/MODELS.md`、相关适配器测试 | 维护者；真实权重另做显式验收 |
| JSON/Markdown schema、页码或表格归一化 | `outputs.py`、`documents.py`、`docs/IO_CONTRACT.md`、`tests/test_outputs.py` 及 API/CLI 测试 | 维护者 |
| 任务状态、取消、重试、批量续跑 | `tasks.py`、`batch.py`、CLI/API 契约与持久清单测试 | 维护者 |
| 桌面版本、入口或端口 | `docscan_swift/__init__.py`、`desktop/package.json`、`tauri.conf.json`、`Cargo.toml`、NSIS 与 `tests/test_desktop_version.py` | 维护者；安装/ relaunch 另跑对应验收 |
| 第三方通知位置 | `docs/THIRD_PARTY_NOTICES.md`、README、`scripts/assemble_desktop_staging.ps1` 的归档路径 | 维护者 |
