# DocScan-Swift 对内维护说明

> 本文件记录维护者、模型运行环境与验收边界；对外入口见根 `README.md`。

## 项目定位与状态

- 本地 OCR 与文档解析工作台，支持 PNG/JPEG/PDF、版面解析、表格、Markdown/JSON。
- 当前核心复杂版面路线：PaddleOCR-VL-1.6 + PP-DocLayoutV2。
- 可选轻档：LightOnOCR-3-0.8B，通过回环 vLLM 接入。
- 后端只监听回环地址；文档不得发送到第三方。
- 本机 RTX 5070 Ti Laptop 12 GB 已完成单页和双页 PDF 的真实 OCR 冒烟。

## 核心目录

- 解析与任务：`docscan_swift/`。
- CLI：`docscan_swift/cli.py`。
- API 与前端：`docscan_swift/app/`、`docscan_swift/web/`。
- 模型适配：Paddle 与 LightOn 适配层不得互相伪装状态。
- 模型权重：`models/`，不入库。
- 任务与结果：`data/`，可由 `DOCSCAN_DATA_DIR` 指向其他本机目录。
- 验收产物：`results/`、`output/`、`reports/`，不入库。

## 环境隔离

- 开发轻环境：`.venv/`。
- Paddle真实环境：`.venv-real/`；不要复用装有 torch 的环境。
- Python 3.12 为首版验证口径；要求范围为 3.11–3.13。
- Paddle 真实路线需要支持 sm_120 的 CUDA 12.9 构建；实测 Paddle 3.3.1 cu129。
- LightOn 真实 Windows vLLM 路线未闭环，不得写成已支持。

## 模型与状态语义

- 无权重或外部 vLLM 未启动时只能为 NOT_READY。
- `complex` 与 `light` 不自动互相 fallback；只有显式 `--allow-fallback` 才允许。
- 表格不能解析时保留 `unparsed`，不得拍平伪装成结构。
- PDF inspect 只读取页数和尺寸，不创建任务、不渲染、不触发识别。
- 批量恢复粒度是文档级，不承诺跨进程细粒度页续跑。

## 命令与验证

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\smoke.py
```

- 当前自动化基线：124 passed。
- 真实 OCR 证据见 `docs/CLI_SMOKE.md`、`docs/LAYOUT_QUALITY.md`。
- 多页真实模型、倾斜或低质扫描、手写、古籍、复杂公式和合并单元格仍未全覆盖。
- 8 GB 显卡与其他 GPU 型号没有真实最低显存结论。

## 更新与发布

- 客户端完整资产包含 Setup EXE、数据分卷和 SHA256SUMS，不维护增量包。
- 下载后逐文件校验，再以 `/S /RELAUNCH` 静默安装并重启。
- Release 实施细节见 `docs/UPDATE_ROUTE.md`；不得只核对 README 版本而漏验资产。
