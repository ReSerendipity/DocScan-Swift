# DocScan-Lite — Phase C：真实 OCR（R2）

- 项目：`C:/Users/Doro/APP/repository/DocScan-Lite`
- 执行日期：2026-11-25（UTC+8）
- 执行者：豆包（DeepSeek V4.1 Flash，未改模型）
- 结论：**`MODEL_TESTED`**（范围：单张原创中文 A4 文档，官方 `PP-DocLayoutV2` 版面 + `PaddleOCR-VL-1.6` VLM，完整 `PaddleOCRVL(pipeline_version="v1.6")` 流水线，Windows 原生 GPU）

## 1. 前置闸门与断点

| 项 | 状态 | 处置 |
|---|---|---|
| TripoSR GPU 进程 | 已结束，`nvidia-smi` 无 compute app | 闸门满足后开始 |
| GPU 空闲 | 12,227 MiB 总，**0 MiB 已用（空闲 11,944 MiB）** | ≥8 GB 闸门通过 |
| `wsl -l -v` | 指挥方基线：仅已停止的 `docker-desktop`，无可用 Linux 发行版 | 未安装 WSL / Docker，走 Windows 原生 |
| `models/` | 不存在 | 新建，未产生第二份权重目录 |
| `models/weights-manifest.json` | 新生成 | 逐文件字节数与 SHA256 |

## 2. 权重：来源、字节数、哈希

- 下载工具：ModelScope SDK `snapshot_download`（宿主 Python 3.12，`modelscope==1.40.1`）
- endpoint：`https://modelscope.cn`（官方域名，未使用镜像）
- 访问 / 下载日期：2026-11-25 10:37–10:40
- 落盘目录：`models/PaddleOCR-VL-1.6`、`models/PP-DocLayoutV2`；清单 `models/weights-manifest.json`

| 文件 | 字节 | SHA256 |
|---|---:|---|
| `PaddleOCR-VL-1.6/model.safetensors` | 1,917,255,968 | `85a479d506a11e724e7285d395c551be69f41dbc16b6342d3cacfb189aed71db` |
| `PP-DocLayoutV2/inference.pdiparams` | 212,170,944 | `45404a84c9fdf91d7bbc94bd47ac4c03649bda84167de04c62bff4726657869a` |
| `PaddleOCR-VL-1.6/tokenizer.json` | 11,189,060 | `c8a215a59183d0d0781adc33bacd3ce6162716f7fd568fb30234a74d69803a7d` |

目录合计：PaddleOCR-VL-1.6 20 个文件 1,930,469,507 bytes；PP-DocLayoutV2 6 个文件 213,774,395 bytes（与工单登记的 213,774,395 完全一致）。

未下载其他候选模型：未使用 `LightOnOCR-3-0.8B`（默认路线实际跑通）、未下载 SAM / Qwen-Image-Layered / LightOnOCR-4B / DeepSeek-OCR。

## 3. 环境路线：三次尝试与最终组合

隔离环境：项目内 `.venv-real`（Python **3.12.10**），**不**继承系统 site-packages，未改动全局 Python / torch / CUDA / FFmpeg / git config。

### 3.1 尝试 1：`paddlepaddle-gpu==3.2.1`（cu126）

工单基线版本。Windows 轮子安装成功，但 `paddle.utils.run_check()` 直接失败：

```text
E1125 ... gpu_resources.cc:98] Mismatched GPU Architecture: The installed PaddlePaddle
package was compiled for 75 80 86 89 ,but your current GPU is 120
RuntimeError: Unsupported GPU architecture
```

RTX 5070 Ti Laptop 为 Blackwell **sm_120**；`3.2.1` 的 cu126 Windows 轮子只编译 sm_75/80/86/89。Paddle 官方安装表明确要求 Blackwell sm_120 使用 **CUDA 12.9 / 13.0** 构建。改用官方 cu129 频道的 **3.3.1** 后 `run_check` 输出 `PaddlePaddle works well on 1 GPU.`，`paddle.device.get_device() = gpu:0`。这是同一 Windows 原生路线内的版本修正，不是更换模型路线。

### 3.2 尝试 2：`--system-site-packages` 复用宿主 torch → DLL 冲突

宿主 `torch 2.11.0+cu128` 自带 cuDNN **9.19.0.56**；paddle 3.3.1（cu129）依赖 cuDNN **9.9.0.52**。两者 DLL 同名（`cudnn_cnn64_9.dll`、`cublas64_12.dll`），先加载谁，另一个就报：

```text
OSError: [WinError 127] 找不到指定的程序。
Error loading "...\torch\lib\cudnn_cnn64_9.dll" or one of its dependencies.
```

反向顺序（paddle 先）同样失败于 `nvidia\cublas\bin\cublas64_12.dll`。结论：Windows 上 torch 与 paddle 不能在同一进程共存。PaddleX 的本地 VLM 是 **Paddle 原生实现**（`PaddleOCRVLForConditionalGeneration`，`paddlex/inference/models/doc_vlm/modeling/paddleocr_vl/*` 只依赖 paddle），不需要 torch；torch 仅因继承 site-packages 被 `modelscope` 的 `find_spec('torch')` 探测到而被动加载。

处置：重建 `.venv-real`，`include-system-site-packages=false`，只安装 paddle 栈与项目 API 依赖。`importlib.util.find_spec('torch')` 为 `None`，`paddlex` / `paddleocr` 正常导入，未下载 2.75 GB torch 轮子。

### 3.3 尝试 3：v1.6 默认版面模型是 PP-DocLayoutV3

首次加载报：

```text
ValueError: Model name mismatch: expected 'PP-DocLayoutV3' but config has 'PP-DocLayoutV2'.
```

PaddleOCR 3.7.0 的 `PaddleOCRVL(pipeline_version="v1.6")` 默认版面模型为 `PP-DocLayoutV3`，而工单只允许 `PP-DocLayoutV2`。流水线源码本身接受两者（`model_name must be PP-DocLayoutV2 or PP-DocLayoutV3`）。处置：显式传 `layout_detection_model_name="PP-DocLayoutV2"` 与 `vl_rec_model_name="PaddleOCR-VL-1.6-0.9B"`；项目适配层改为从模型目录的 `config.json` / `inference.yml` 自动读取真实名称，不再依赖默认值。

### 3.4 最终版本组合

| 组件 | 版本 |
|---|---|
| Python | 3.12.10（`.venv-real`，无系统继承） |
| paddlepaddle-gpu | **3.3.1**（官方 cu129 频道） |
| paddleocr | **3.7.0** |
| paddlex | 3.7.2 |
| numpy | 2.3.5 |
| modelscope / modelscope-hub | 1.40.3 / 0.7.2 |
| Pillow / fastapi / uvicorn | 12.3.0 / 0.165.0 / 0.54.0 |
| torch | **未安装（不需要）** |

`pip check`：**No broken requirements found.（exit 0）**。

## 4. 样本与推理命令

样本为原创合成文档（无版权文本）：A4 竖版 **1654×2339 px / 200 DPI**，273,435 bytes，SHA256 `1db7f8af1bbba44fbe998bbd535bc938c41496d97ced8af54e9ab13cbc74a68f`。版面包含：中文标题、英文副标题、编制信息行、**双栏中文正文（各 3 段）**、4 列 5 行指标表（含表头）、脚注。

推理入口：`scripts/run_paddle_real.py`（采样 `nvidia-smi`、记录加载/推理耗时、导出官方结果、校验关键词）。

```powershell
cd C:\Users\Doro\APP\repository\DocScan-Lite
$env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = "True"
.venv-real\Scripts\python.exe scripts\run_paddle_real.py `
  --image results\real-20261125-110004\input.png `
  --output-dir results\real-20261125-110004 `
  --layout-dir models\PP-DocLayoutV2 --vlm-dir models\PaddleOCR-VL-1.6 `
  --device gpu --pipeline-version v1.6 `
  --layout-model-name PP-DocLayoutV2 --vlm-model-name PaddleOCR-VL-1.6-0.9B
```

官方流水线参数：`PaddleOCRVL(pipeline_version="v1.6", use_doc_orientation_classify=False, use_doc_unwarping=False, use_layout_detection=True)`，batch 1；未开启图表 / 印章识别，未开启 OCR-for-image-block。

## 5. 指标

来源：`results/real-20261125-110004/metrics.json`（最终一次运行 11:04:29 起，`nvidia-smi` 0.5 s 采样 42 点）

| 指标 | 值 |
|---|---|
| 退出码 | 0 |
| 布局 + VLM | PP-DocLayoutV2（FP32 静态图）+ PaddleOCR-VL-1.6（**BF16**，`vl_rec_model.dtype="bfloat16"` 实测） |
| 输入 | 1654×2339 / 200 DPI，batch 1 |
| 导入 / 加载 / 推理 | 4.642 s / **11.702 s** / **20.919 s** |
| 峰值显存 | **8,786 MiB**（加载前空闲 11,944 MiB） |
| 输出 Markdown | 1,978 字符（2,923 bytes） |
| 版面块 | 11：7 text、1 doc_title、1 paragraph_title、1 table、1 vision_footnote |
| 表格 | 1 个，5×4 全部单元格 |

同一进程连续三次运行（11:01、11:03、11:05）：加载 11.7–19.8 s、推理 11.8–20.9 s、峰值显存 8,784–8,786 MiB。首次包含 CUDA / 图编译预热，差异属正常范围。

## 6. 输出复核

目录 `results/real-20261125-110004/`：

- `input.png`、`input.meta.json`（样本规格与内容声明）
- `official/input_res.json`、`official/input.md`（官方 `save_to_json` / `save_to_markdown`）
- `output.md`、`output.json`、`metrics.json`、`run.log`、`console-02/03/04.log`
- `api-result.md`、`api-result.json`、`api-acceptance.json`、`service.log`
- 失败留痕：`results/real-20261125-104639/`（尝试 1/2，paddle 3.2.1 sm_120 + torch DLL 冲突，exit 1）；本目录 `console.log`（PP-DocLayoutV3 名称错配，exit 1）

内容校验（`metrics.json.content_checks`，全部 `true`）：

- 中文标题「智能运维」、指标「设备健康度」命中；
- 英文行 `Intelligent` / `Maintenance` 命中；
- 表格数值 `91.2` 命中；
- Markdown 非空。

逐项对照原稿：标题、英文副标题、双栏 6 段正文、表头 4 列、4 行数据（含 `+1.2`、`-1.8pp`）、脚注均被识别；表格导出为 HTML `<table>`，5×4 单元格齐全，项目解析为 `grid.rows` 且 `unparsed` 为 `null`。已知瑕疵：一个空版面块在 Markdown 中留下 1 处额外空行；英文副标题与编制信息被合并为同一文本块，标题块排在其后。

## 7. 项目链路验收（真实服务 + API）

`scripts/accept_paddle_api.py` 启动真实 Uvicorn（`python -m docscan_lite --port 8765`），环境变量：

```text
DOCSCAN_PADDLE_LAYOUT_DIR=<project>\models\PP-DocLayoutV2
DOCSCAN_PADDLE_VLM_DIR=<project>\models\PaddleOCR-VL-1.6
DOCSCAN_PADDLE_DEVICE=gpu
DOCSCAN_DATA_DIR=<project>\results\real-20261125-110004\service-data
```

| 检查 | 结果 |
|---|---|
| `/api/health` | `status=ok`，`bind=127.0.0.1` |
| `/api/models` `complex` | `readiness_status=READY`，`model_id=PaddleOCR-VL-1.6-0.9B` |
| `POST /api/tasks` | **202**，`model=complex`、`language=zh`、`dpi=200`、`segment=false` |
| 任务终态 | **`SUCCEEDED`**（项目终态名，等价工单要求的 DONE），37.764 s，progress 100% |
| 页面状态 | `SUCCEEDED`，11 blocks / 1 table / 0 warnings |
| 下载 Markdown | 2,942 bytes，`chinese_title` / `chinese_metric` / `english_line` / `table_value` 全命中 |
| 下载 JSON | 20,367 bytes，`combined_markdown` 非空，`grid` 5×4 完整 |

回归测试（项目 `.venv`）：`.venv\Scripts\python.exe -m pytest -q` → **36 passed**（exit 0）；`compileall` exit 0。

## 8. 未测项

- 多页 PDF、扫描倾斜 / 低质 / 阴影、手写体、古籍竖排、公式、复杂合并单元格、空白页。
- LightOnOCR-3-0.8B 与 vLLM 路线（默认路线可行，按工单未评估）。
- 8 GB 显卡、其他 GPU 型号与不同驱动；`vl_rec_max_concurrency`、`layout_threshold`、`merge_layout_blocks` 等调优参数。
- UI 浏览器端到端（本轮只验 API 与静态页面可达，未跑真实浏览器交互）。
- 长页分段（本次以 `segment=false` 规避；分段路径只有单元测试覆盖）。

## 9. 变更与副作用

- 新增 `scripts/run_paddle_real.py`（官方流水线真实推理 + 显存 / 耗时 / 内容校验）
- 新增 `scripts/accept_paddle_api.py`（真实服务 API 上传与结果验收）
- 修改 `docscan_lite/adapters/paddle.py`：新增 `_model_name_from_dir`，从模型目录元数据读取 `layout_detection_model_name` / `vl_rec_model_name`，修复 v1.6 默认 `PP-DocLayoutV3` 与本地 V2 目录的名称错配
- 更新 `README.md`（状态、Windows 原生环境路线、实测指标、复现命令、已知限制）、`docs/MODELS.md`（实测章节、权重哈希、DLL 冲突说明、显存边界）
- `.gitignore` 增加 `.venv-real/`、`models/`、`results/`
- 未改上游 PaddleOCR / PaddleX 源码；未改全局 Python / torch / CUDA / git config；未改其他项目
- 未 push、未建 PR / Issue / Release / tag；未注册计划任务
- 磁盘：C 盘空闲 41.80 GB → **29.63 GB**（`.venv-real` 5,011.8 MB、`models` 2,045.1 MB、其余为 pip 缓存与 wheel）

## 10. 仓库状态

- 提交前 HEAD：`0bbb0f8`（DocScan-Lite 品牌名修正）
- 本轮只新增一笔本地 DCO 提交（`git commit -s`），不改写旧提交；提交后工作树干净
- 无远程（`git remote -v` 为空）；`models/`、`results/`、`.venv-real/` 由 `.gitignore` 忽略
