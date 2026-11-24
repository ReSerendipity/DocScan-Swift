# DocuLens Lite

本地 OCR 与文档解析工作台：导入 PNG / JPEG / 扫描 PDF，在本机逐页渲染，输出保留阅读顺序、表格结构与公式的 Markdown / JSON。

不是云 OCR、通用聊天或网盘扫描工具。后端只监听 `127.0.0.1`，文档不会发送到第三方；LightOnOCR 适配层也只允许字面回环地址。

## 当前验证状态

- 状态：`CODE_READY_MODEL_UNTESTED`
- 已完成：源码、输入校验、PDF 本地渲染、长页分段、任务状态、取消 / 重试 / 超时边界、Markdown / JSON 输出。
- 自动化测试：`36 passed`；`compileall` 与 `pip check` 通过。
- 开发模式 HTTP 冒烟：`PASS`，真实 Uvicorn + PNG 上传 + `NOT_READY` + 页面预览，无模型推理。
- 真实浏览器冒烟：`PASS`，覆盖 PNG / PDF 原生文件选择、模型切换、语言 / DPI、重试、Markdown / JSON 标签与空文本边界。
- 未完成：**真实 OCR 未执行**。本轮未下载权重，未运行 PaddleOCR、LightOnOCR、vLLM 或 GPU 推理。
- 无权重时显示 `NOT_READY`，保留页面预览，不生成伪造识别文本。

## 功能

- PNG / JPEG / PDF 导入；按文件签名和解析器校验，不信任扩展名。
- PDF 使用 `pypdfium2` 本地逐页渲染；记录请求 DPI、实际 DPI、页尺寸与空白页。
- 轻档 LightOnOCR-3-0.8B / 复杂版面 PaddleOCR-VL-1.6 按需适配，不预加载推理依赖。
- 原图与文本对照、页面列表、进度、取消、失败重试、复制与下载。
- 长页纵向重叠分段；JSON 保留分段边界与页码，Markdown 保留分页注释。
- 表格解析 HTML / Markdown 单元格，保留 `rowspan` / `colspan` 与展开网格；无法解析时明确标记 `unparsed`，不拍平冒充结构。
- LightOnOCR grounding 标签与边界框；PaddleOCR 官方 `parsing_res_list` 块顺序与边界框。
- 空结果、异常、无效文件、PDF 渲染失败、模型未就绪、任务超时均有独立状态。

## 安装与启动

需要 Python 3.11–3.13。首版开发验证使用 Python 3.12。

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m doculens_lite
```

打开 `http://127.0.0.1:8765`。可用 `--port` 更换端口；服务地址仍固定为回环。

任务文件和结果写入项目内 `data/`，已被 `.gitignore` 排除。可用 `DOCULENS_DATA_DIR` 改到其他本机目录。

## 无模型开发模式

直接启动即可导入样例并创建任务。应用会先本地渲染，再检查模型；未配置权重或推理服务时，任务进入 `NOT_READY`，不调用模型。

```bash
.venv/Scripts/python -m doculens_lite --check
```

## 模型配置

模型不会随项目安装，也不会由应用自动下载。完整官方链接、许可、体积、版本约束与显存证据见 [docs/MODELS.md](docs/MODELS.md)。

### PaddleOCR-VL-1.6（默认复杂版面档）

按官方文档安装推理依赖，并将官方权重目录放在本机：

```bash
python -m pip install paddlepaddle-gpu==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
python -m pip install -U "paddleocr[doc-parser]>=3.6.0"
export DOCULENS_PADDLE_LAYOUT_DIR="/path/to/PP-DocLayoutV2"
export DOCULENS_PADDLE_VLM_DIR="/path/to/PaddleOCR-VL-1.6"
export DOCULENS_PADDLE_DEVICE="gpu"
```

Windows 上 PP-DocLayoutV2 官方模型卡建议 WSL 或 Docker；真实推理验收优先在 WSL2 / 官方支持环境进行。必须显式提供两个模型目录，避免官方流水线自动下载。

### LightOnOCR-3-0.8B（可选轻档）

按官方仓库安装 vLLM 兼容组合并手动启动服务。官方快速开始固定 vLLM 0.30.0 / Transformers 5.16.1；不要随意升级到已声明不兼容的版本。

```bash
vllm serve lightonai/LightOnOCR-3-0.8B \
  --limit-mm-per-prompt '{"image": 1}' \
  --max-model-len 18000 \
  --mm-processor-cache-gb 0 \
  --no-enable-prefix-caching \
  --port 8010
export DOCULENS_LIGHTON_BASE_URL="http://127.0.0.1:8010/v1"
export DOCULENS_LIGHTON_MODEL="lightonai/LightOnOCR-3-0.8B"
```

以上命令只是用户显式配置说明，本轮未执行。Windows 原生 vLLM 支持不能假定，应按官方矩阵选择 WSL2 / Linux 或兼容环境。

## 显存口径

- PaddleOCR-VL 官方文档提供 RTX 3060 调优参数，NVIDIA 官方规格确认该型号有 12GB 版本；这是官方部署依据，不是实测最低显存保证。
- LightOnOCR-3-0.8B 未找到官方最低消费级显存声明；全景文档的 6/8GB 是估算。
- 权重体积不等于运行时显存；页面分辨率、KV cache、版面模型、分段和并发都会影响占用。
- 当前不承诺 6GB / 8GB 可运行，也不声称任何真实模型已测通。

## 测试与开发冒烟

```bash
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python scripts/smoke.py
```

测试覆盖文件签名、PDF 页数与渲染失败、空白页、长页分段、表格跨度、grounding 坐标、LightOnOCR 成功 / 空结果 / HTTP 异常 / 重定向、PaddleOCR 官方结果解析、任务成功 / 未就绪 / 失败 / 取消 / 重试 / 超时，以及 API 下载和跨源写入拒绝。

`scripts/smoke.py` 会启动真实本地 Uvicorn 服务，通过 HTTP 导入 PNG、创建任务并确认 `NOT_READY` 与页面预览；证据写入 `output/smoke-<timestamp>/`。它不运行模型推理。

## 输出 schema

JSON 顶层包含：

- `schema_version`、`generated_at`、`task`
- `document.page_count`、`document.pages`
- `combined_markdown`

每页包含 `page_index`、`page_number`、尺寸、实际 DPI、空白标记、`markdown`、`blocks`、`tables`、`segments`、`warnings` 和状态。边界框归一化到页面的 0–1；表格 `grid` 使用 `rows` 数组的单元格索引，保留合并单元格。

## 已知限制

- 取消和超时只能在页面 / 分段边界生效；已经进入同步模型调用后不能安全强杀，UI 会显示 `CANCEL_REQUESTED`，调用返回后再落取消状态。
- 长页重叠分段可能在边界重复文本或拆开表格行；分段信息会写入 JSON 和警告。
- 中文、古籍、手写体、模糊公式、复杂合并单元格需要真实样本验收，不能用基准分数代替。
- 任务元数据保存在内存中；重启后旧任务不出现在当前列表，磁盘文件仍保留在 `data/`。
- 首版不执行方向分类、文档矫正、云 OCR 或自动模型下载。

## 目录

```text
doculens_lite/
  adapters/       LightOnOCR 与 PaddleOCR 按需适配
  web/            无构建步骤的本地工作台
  api.py          回环 API 与静态页面
  documents.py    输入校验、PDF 渲染、长页分段
  outputs.py      Markdown / JSON、表格与坐标归一化
  tasks.py        串行任务、进度、取消、重试与超时
  models.json     模型清单与许可元数据
tests/            自动化测试
scripts/smoke.py  开发模式 HTTP 冒烟
docs/MODELS.md    模型与显存证据
```

## 许可

本项目外壳代码为 Apache-2.0，见 [LICENSE](LICENSE)。上游代码和模型权重保留各自许可；权重不入库、不随安装包分发。归属与边界见 [NOTICE](NOTICE)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和 [docs/MODELS.md](docs/MODELS.md)。
