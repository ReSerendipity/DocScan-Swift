# DocScan Swift

[![CI](https://img.shields.io/github/actions/workflow/status/ReSerendipity/DocScan-Swift/ci.yml?branch=main)](https://github.com/ReSerendipity/DocScan-Swift/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/ReSerendipity/DocScan-Swift)](LICENSE)

本地 OCR 与文档解析工作台：导入 PNG / JPEG / 扫描 PDF，在本机逐页渲染，输出保留阅读顺序、表格结构与公式的 Markdown / JSON。

不是云 OCR、通用聊天或网盘扫描工具。后端只监听 `127.0.0.1`，文档不会发送到第三方；LightOnOCR 适配层也只允许字面回环地址。

> 治理规范：[ReSerendipity/.github/governance](https://github.com/ReSerendipity/.github/tree/main/governance)

## 当前验证状态

- 状态：`MODEL_TESTED`（范围：单张原创中文 A4 文档，PP-DocLayoutV2 版面检测 + PaddleOCR-VL-1.6 VLM，Windows 原生 GPU）
- 已完成：源码、输入校验、PDF 本地渲染、长页分段、任务状态、取消 / 重试 / 超时边界、Markdown / JSON 输出。
- 多页 PDF 契约已覆盖（合成双页 fixture + fake OCR）；真实模型双页 PDF 已完成冒烟，更大样本与复杂扫描质量仍待扩展。
- 轻档 LightOnOCR 回环假服务契约已覆盖（成功 / 空结果 / HTTP 异常 / 重定向 / 重试）；vLLM 未启动时仍为 `NOT_READY`，真实轻档链路未验收。
- 自动化测试：CI 固定 Python 3.12，运行 ruff、CLI mypy 与 pytest；`compileall` 与 `pip check` 为本地补充验证。
- 真实 OCR 已扩展至双页 PDF：`EXIT=0`、75.5 s、峰值显存 9,801 MiB、两页均 SUCCEEDED、12/12 表格单元格、无 `unparsed`；详见 [docs/CLI_SMOKE.md](docs/CLI_SMOKE.md)。
- 开发模式 HTTP 冒烟：`PASS`，真实 Uvicorn + PNG 上传 + `NOT_READY` + 页面预览，无模型推理。
- 真实浏览器冒烟：PNG 真实模型链路 `PASS`（R4）；R5-A 准备阶段已覆盖 PNG / PDF 文件选择、页数预览、`NOT_READY` 按钮禁用与无任务创建。
- 真实 OCR（2026-11-25，RTX 5070 Ti Laptop 12GB）：官方权重经 ModelScope 下载并校验 SHA256；页面 1654×2339 / 200 DPI；模型加载 11.7 s；版面 + VLM 推理 20.9 s；峰值显存 8,786 MiB；VLM BF16、版面 FP32。
- 输出：11 个版面块、1 个 5×4 表格；Markdown 含中文标题、英文行与全部表格单元格，无 `unparsed`。
- 项目 API：真实服务 `READY`，上传同一页面后任务 `SUCCEEDED`（37.8 s），Markdown / JSON 均可下载且内容校验通过。
- 未覆盖：更大规模真实模型多页 PDF、倾斜或低质扫描、手写体、古籍、公式、复杂合并单元格、8 GB 显卡与其他 GPU 型号。
- 无权重时仍显示 `NOT_READY`，保留页面预览，不生成伪造识别文本。

## 功能

- PNG / JPEG / PDF 导入；按文件签名和解析器校验，不信任扩展名。
- 文件选择时通过 `/api/inspect` 预览页数；只读取 PDF 页数与页面尺寸，不创建任务、不渲染页面、不触发识别。
- PDF 使用 `pypdfium2` 本地逐页渲染；记录请求 DPI、实际 DPI、页尺寸与空白页。
- 轻档 LightOnOCR-3-0.8B / 复杂版面 PaddleOCR-VL-1.6 按需适配，不预加载推理依赖。
- 原图与文本对照、页面列表、进度、取消、失败重试、复制与下载。
- 批量导入文件或目录，按持久清单跳过已完成文档并续跑失败文档；恢复粒度为文档级。
- 长页纵向重叠分段；JSON 保留分段边界与页码，Markdown 保留分页注释。
- 表格解析 HTML / Markdown 单元格，保留 `rowspan` / `colspan` 与展开网格；无法解析时明确标记 `unparsed`，不拍平冒充结构。
- LightOnOCR grounding 标签与边界框；PaddleOCR 官方 `parsing_res_list` 块顺序与边界框。
- 空结果、异常、无效文件、PDF 渲染失败、模型未就绪、任务超时均有独立状态。

**工作台实拍（2026-12-14，真实运行界面，示例输入为程序化合成文档页）**

![主界面：导入区、模型就绪状态（PaddlePaddle READY / lightonai NOT_READY）与识别选项](docs/assets/readme-docscan-swift-01-home-20261214.png)

![识别完成态：任务 SUCCEEDED、进度 100%、页面渲染预览与 Markdown 输出，附下载入口](docs/assets/readme-docscan-swift-02-result-20261214.png)

![同一任务的 JSON 页签：结构化识别结果（page_index/status/markdown）](docs/assets/readme-docscan-swift-03-json-20261214.png)

*图注：在真实本地服务中导入一张程序化合成的中英文测试文档（含表格），用默认复杂版面档 PaddleOCR-VL-1.6 完成识别；上图为主界面与两档模型状态（轻档未启动外部服务如实显示 `NOT_READY`），中图为 `SUCCEEDED` 后的页面预览 + Markdown，下图为 JSON 结构化输出。画面仅截取页面相关区域，不含本机路径等可识别元素。*

## 安装与启动

已验证 Python 3.12（CI 固定 3.12）；兼容 3.11–3.13，未逐一验证。

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m docscan_swift
```

打开 `http://127.0.0.1:8765`。可用 `--port` 更换端口；服务地址仍固定为回环。

任务文件和结果写入项目内 `data/`，已被 `.gitignore` 排除。可用 `DOCSCAN_DATA_DIR` 改到其他本机目录。

## 命令行（CLI）

桌面安装器会把 `docscan` 注册到当前用户 PATH；安装包内使用自带 runtime，无需用户安装 Python。源码直跑：

```bash
python docscan_swift/cli.py --help
python -m docscan_swift.cli models list --json
```

常用示例：

```bash
docscan inspect scan.pdf --json
docscan tasks submit scan.pdf --model complex -o output --json
docscan tasks list --json
docscan tasks get <task_id> --json
docscan tasks cancel <task_id> --json
docscan tasks retry <task_id> --json
docscan pages image <task_id> 0 -o output --json
docscan download <task_id> markdown -o output --json
docscan models list --json
docscan model status --json
docscan engines list --json
docscan batch run scans/ --manifest output/batch.json --model complex -o output/batch-results --json
docscan batch resume --limit 10 --json
docscan serve --port 8765
docscan system health --json
docscan system gpu --json
```

- 全局开关 `--json` / `--server` / `--data-dir` / `--no-remote` / `--verbose` 可出现在子命令前后任意位置；`--json` 时 stdout 只有一行严格 JSON，其余输出走 stderr。
- 退出码：`0` 成功 / `1` 运行时错误 / `2` 用法错误 / `3` 未就绪（缺权重、外部 vLLM 未启动）。
- `tasks submit` 默认等待终态；`--no-wait` 派生独立 worker 立即返回任务 id。跨进程状态从 `data/tasks/<id>/task.json` 读取，`tasks cancel` 写 `cancel.flag` 让运行中的任务在下一个边界中止。
- `inspect` / `tasks` / `pages` / `download` / `batch` 会优先复用常驻服务（显式 URL > `DOCSCAN_CLI_SERVER` > `data/.server_port`）；`--no-remote` 强制直调，远端异常一律回落同引擎直调。
- 模型 id 严格校验；`light` 未就绪默认不跨引擎回落，显式 `--allow-fallback` 才切到 `complex` 并在结果里标记 `engine_fallback`。
- 方案与取舍见 [docs/ADR-CLI.md](docs/ADR-CLI.md)；复用 KPI 与真实 OCR 冒烟见 [docs/CLI_SMOKE.md](docs/CLI_SMOKE.md)。
- 批量清单、状态机与字段定义见 [docs/IO_CONTRACT.md](docs/IO_CONTRACT.md)；真实与合成版面质量对照见 [docs/LAYOUT_QUALITY.md](docs/LAYOUT_QUALITY.md)。

## 桌面更新

客户端「检查更新」与官网下载共用同一套完整资产：`DocScan-Swift-Setup-v<version>.exe` + `DocScan-Swift-Data.7z.001..NNN` + `SHA256SUMS`；全部下载到 `%LOCALAPPDATA%\DocScan-Swift\updates\<version>`，逐文件校验 SHA256 后以 `/S /RELAUNCH` 静默安装并由安装器自动重启应用；不维护增量包第二套资产。详见 [docs/UPDATE_ROUTE.md](docs/UPDATE_ROUTE.md)。

## 无模型开发模式

直接启动即可导入样例并创建任务。应用会先本地渲染，再检查模型；未配置权重或推理服务时，任务进入 `NOT_READY`，不调用模型。

```bash
.venv/Scripts/python -m docscan_swift --check
```

## 模型配置

模型不会随项目安装，也不会由应用自动下载。完整官方链接、许可、体积、版本约束与显存证据见 [docs/MODELS.md](docs/MODELS.md)。

### PaddleOCR-VL-1.6（默认复杂版面档）

Windows 原生 GPU 路线已在本机实测（RTX 5070 Ti Laptop 12GB，sm_120）。隔离环境与依赖：

```powershell
python -m venv .venv-real
.venv-real\Scripts\python -m pip install paddlepaddle-gpu==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu129/
.venv-real\Scripts\python -m pip install -U "paddleocr[doc-parser]>=3.6.0"
.venv-real\Scripts\python -m pip install -r requirements.txt
```

- `paddlepaddle-gpu==3.2.1`（cu126）的 Windows 轮子只编译了 sm_75 / 80 / 86 / 89；在 RTX 50 系（sm_120）上 `paddle.utils.run_check()` 报 `RuntimeError: Unsupported GPU architecture`。官方安装表要求 Blackwell sm_120 使用 CUDA 12.9 / 13.0 构建，因此实测版本为 **3.3.1（cu129）**。
- 该环境**不要**继承装有 torch 的系统 site-packages：torch 2.11 自带 cuDNN 9.19，paddle 3.3.1 cu129 依赖 cuDNN 9.9，同名 DLL 会报 `OSError WinError 127`。PaddleOCR-VL 的本地 VLM 走 Paddle 原生实现，不需要 torch。
- v1.6 流水线默认版面模型是 `PP-DocLayoutV3`；使用官方 `PP-DocLayoutV2` 时必须同时传入模型名。应用会从模型目录的 `config.json` / `inference.yml` 读取真实名称，避免 `Model name mismatch`。

权重与启动：

```powershell
$env:DOCSCAN_PADDLE_LAYOUT_DIR = "<仓库根>\models\PP-DocLayoutV2"
$env:DOCSCAN_PADDLE_VLM_DIR = "<仓库根>\models\PaddleOCR-VL-1.6"
$env:DOCSCAN_PADDLE_DEVICE = "gpu"
.venv-real\Scripts\python -m docscan_swift
```

必须显式提供两个模型目录，避免官方流水线自动下载。权重不入库；本机放置于项目内 `models/`（已被 `.gitignore` 忽略）。

### LightOnOCR-3-0.8B（可选轻档）

按官方仓库安装 vLLM 兼容组合并手动启动服务。官方快速开始固定 vLLM 0.30.0 / Transformers 5.16.1；不要随意升级到已声明不兼容的版本。

```bash
vllm serve lightonai/LightOnOCR-3-0.8B \
  --limit-mm-per-prompt '{"image": 1}' \
  --max-model-len 18000 \
  --mm-processor-cache-gb 0 \
  --no-enable-prefix-caching \
  --port 8010
export DOCSCAN_LIGHTON_BASE_URL="http://127.0.0.1:8010/v1"
export DOCSCAN_LIGHTON_MODEL="lightonai/LightOnOCR-3-0.8B"
```

以上命令只是用户显式配置说明，本轮未执行。Windows 原生 vLLM 支持不能假定，应按官方矩阵选择 WSL2 / Linux 或兼容环境。

## 显存口径

- 本机实测（RTX 5070 Ti Laptop 12GB，空闲 11,944 MiB）：加载 PP-DocLayoutV2 + PaddleOCR-VL-1.6 并完成单页 1654×2339 推理，峰值显存 **8,786 MiB**。
- PaddleOCR-VL 官方文档提供 RTX 3060 调优参数，NVIDIA 官方规格确认该型号有 12GB 版本；这是官方部署依据，不是实测最低显存保证。
- LightOnOCR-3-0.8B 未找到官方最低消费级显存声明；全景文档的 6/8GB 是估算。
- 权重体积不等于运行时显存；页面分辨率、KV cache、版面模型、分段和并发都会影响占用。
- 当前不承诺 6GB / 8GB 可运行；8,786 MiB 是本机单页实测值，不是最低显存结论。

## 测试与开发冒烟

```bash
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python scripts/smoke.py
```

测试覆盖文件签名、PDF 页数与逐页渲染、双页 PDF 的 Markdown 分页注释与 JSON 页字段、空白页、长页分段、表格跨度、grounding 坐标、LightOnOCR 成功 / 空结果 / HTTP 异常 / 重定向 / 失败后重试 / 未启动服务 `NOT_READY`、PaddleOCR 官方结果解析、任务成功 / 未就绪 / 失败 / 取消 / 重试 / 超时、重复重试拒绝，以及 API 下载、页数预览和跨源写入拒绝。

`scripts/smoke.py` 会启动真实本地 Uvicorn 服务，通过 HTTP 导入 PNG、创建任务并确认 `NOT_READY` 与页面预览；证据写入 `output/smoke-<timestamp>/`。它不运行模型推理。

`scripts/browser_real.py` 支持 PNG / JPEG / PDF 输入；PNG 路径保持原有断言。`--prepare-only` 在 NOT_READY 开发模式下验证文件选择、页数预览（PDF 必带 `--expected-pages`）、开始按钮禁用与不创建任务，不触发识别。真实阶段对 PDF 额外断言任务页数与 Markdown 分页注释。

```powershell
.venv-real\Scripts\python.exe scripts/browser_real.py `
  --prepare-only --base-url http://127.0.0.1:8874 `
  --input <自备双页 PDF 路径> --expected-pages 2
```

真实推理与 API 验收（需要 `.venv-real` 与本地权重）：

```powershell
.venv-real\Scripts\python scripts\run_paddle_real.py `
  --image results\real-20261125-110004\input.png `
  --output-dir results\real-20261125-110004 `
  --layout-dir models\PP-DocLayoutV2 --vlm-dir models\PaddleOCR-VL-1.6 `
  --device gpu --pipeline-version v1.6
.venv-real\Scripts\python scripts\accept_paddle_api.py `
  --image results\real-20261125-110004\input.png `
  --output-dir results\real-20261125-110004 `
  --layout-dir models\PP-DocLayoutV2 --vlm-dir models\PaddleOCR-VL-1.6 --port 8765
```

`run_paddle_real.py` 调用官方 `PaddleOCRVL(pipeline_version="v1.6")` 完整版面 + VLM 流水线，采样 `nvidia-smi` 记录峰值显存，输出官方 Markdown / JSON、`metrics.json` 与 `run.log`。`accept_paddle_api.py` 启动真实服务、通过 `POST /api/tasks` 上传样本、轮询到终态并下载两种结果，写出 `api-acceptance.json`。

## 输出 schema

JSON 顶层包含：

- `schema_version`、`generated_at`、`task`
- `document.page_count`、`document.pages`
- `combined_markdown`

每页包含 `page_index`、`page_number`、尺寸、实际 DPI、空白标记、`markdown`、`blocks`、`tables`、`segments`、`warnings` 和状态。边界框归一化到页面的 0–1；表格 `grid` 使用 `rows` 数组的单元格索引，保留合并单元格。

## 已知限制

- 取消和超时只能在页面 / 分段边界生效；已经进入同步模型调用后不能安全强杀，UI 会显示 `CANCEL_REQUESTED`，调用返回后再落取消状态。
- 每个任务最多派生一笔重试；需要再次重试时，应对最新失败尝试发起，避免并发创建重复任务。前端在活动任务期间禁用「开始识别」。
- 批量续跑按“输入 SHA-256 + 引擎/参数”跳过已完成文档，不做页级检查点；不要并发运行同一个批量清单。详见 [docs/IO_CONTRACT.md](docs/IO_CONTRACT.md)。
- 多页 PDF 已有 fake OCR 契约与真实双页冒烟；更大样本的分页质量、复杂表格与下载内容验收仍待扩展。
- 页数预览只返回前 8 页的页面尺寸，页数为完整计数；超过 `DOCSCAN_MAX_PAGES` 时前端提示并禁用开始。
- 长页重叠分段可能在边界重复文本或拆开表格行；分段信息会写入 JSON 和警告。单页 PNG 高于 `DOCSCAN_SEGMENT_HEIGHT`（默认 2200）时同样会触发分段，可用 API 的 `segment=false` 关闭。
- 空白版面块会在 Markdown 中留下额外空行；本机样本出现 1 处。相邻小字号行（英文副标题与版本信息）可能被合并为一个文本块。
- 中文、古籍、手写体、模糊公式、复杂合并单元格需要更多真实样本验收，不能用基准分数代替。
- API 当前进程的任务列表来自内存；CLI 可跨进程读取磁盘元数据。服务重启后 API 列表不自动恢复，磁盘文件仍保留在 `data/`。
- 首版不执行方向分类、文档矫正、云 OCR 或自动模型下载。

## 目录

```text
docscan_swift/
  adapters/       LightOnOCR 与 PaddleOCR 按需适配
  web/            无构建步骤的本地工作台
  api.py          回环 API 与静态页面
  cli.py          命令行入口（models/model/engines/batch/serve…）
  cli_service.py  常驻服务复用与回落
  cli_remote.py   CLI → 常驻服务 HTTP 客户端
  cli_output.py   输出与退出码契约
  config.py       环境变量与路径解析
  models.py       模型清单加载
  errors.py       错误类型
  portfile.py     端口文件读写
  __main__.py     `python -m docscan_swift` 入口
  batch.py        文档级批量编排、持久清单与断点续跑
  documents.py    输入校验、PDF 渲染、长页分段
  outputs.py      Markdown / JSON、表格与坐标归一化
  tasks.py        串行任务、进度、取消、重试与超时
  models.json     模型清单与许可元数据
tests/                      自动化测试
scripts/smoke.py            开发模式 HTTP 冒烟
scripts/run_paddle_real.py  官方 PaddleOCR-VL 真实推理 + 显存/耗时遥测
scripts/accept_paddle_api.py 真实服务 API 上传与结果验收
docs/MODELS.md              模型、许可与实测显存证据
```

## 许可

本项目外壳代码为 Apache-2.0，见 [LICENSE](LICENSE)。上游代码和模型权重保留各自许可；权重不入库、不随安装包分发。归属与边界见 [NOTICE](NOTICE)、[THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) 和 [docs/MODELS.md](docs/MODELS.md)。

## 架构

组件依赖、数据流、外部运行时与变更影响面见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 发布与更新（FAM-07/08/09）

- FAM-07：Release 强制 `SHA256SUMS` + `SHA256SUMS.sig`（SSH Ed25519，`family-release-2026` / `family-release`）。更新器先验签、再校验安装包与分卷；缺签名拒绝更新。发布时执行 `scripts/release/sign_release.ps1`。
- FAM-08：`family_update.ps1` 助手备份 `app/`、等待安装结果、轮询 `http://127.0.0.1:{port}/api/health`，失败回滚并重启旧版本；NSIS 失败分支写入结果文件。
- FAM-09：内置 `family_licensing.py`，提供 `/license` 与 `/api/license/*`；EULA 接受记录持久化。

## English

DocScan Swift is a local OCR and document-parsing workbench. It imports PNG/JPEG or scanned PDF files, renders pages on the machine, and outputs Markdown/JSON that preserves reading order, table structure, and formulas. The backend listens only on 127.0.0.1, so documents never leave the computer, and the optional LightOnOCR adapter accepts literal loopback addresses only. Run it with `python -m docscan_swift` (default http://127.0.0.1:8765) or through the `docscan` CLI. Model weights are neither bundled nor auto-downloaded: the default complex pipeline needs PP-DocLayoutV2 and PaddleOCR-VL-1.6 under `models/`, while the lightweight tier talks to a user-started, vLLM-compatible LightOnOCR-3-0.8B service. Without weights the app reports NOT_READY and never fabricates recognition text.

![Recognized result: page preview plus Markdown output with download links](docs/assets/readme-docscan-swift-02-result-20261214.png)

*Caption: a completed task in the real running local workbench — status `SUCCEEDED`, progress 100%, rendered page preview and Markdown output, with Markdown/JSON download links. Input is a programmatically generated synthetic document; screenshot taken on 2026-12-14.*
