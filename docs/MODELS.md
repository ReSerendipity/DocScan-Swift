# 模型清单、许可与显存口径

核查日期：2026-11-24。本文档区分代码许可、权重许可、权重文件体积、运行时显存与官方部署指导。

## 共同原则

- 本项目外壳代码采用 Apache-2.0；该许可不覆盖上游代码或模型权重。
- 仓库不包含任何模型权重、LoRA、VAE、数据集或大型运行时，也不随安装包分发权重。
- 应用不会自动下载模型。LightOnOCR 只连接用户显式启动的回环服务；PaddleOCR 只接受显式本地模型目录。
- 无权重或无推理依赖时显示 `NOT_READY`，不生成伪造 OCR 文本。
- 当前状态：**`MODEL_TESTED`**（2026-11-25），PaddleOCR-VL-1.6 + PP-DocLayoutV2 已在 Windows 原生 GPU 上完成单页真实推理；轻档 LightOnOCR 仍为契约测试，真实链路未验收；见「本机实测」。

## 首版模型

| 档位 | 模型 | 官方实现 | 代码许可 | 权重许可 | 主权重文件 | 消费级显存依据 |
|---|---|---|---|---|---|---|
| 复杂版面（默认） | PaddleOCR-VL-1.6，0.9B | `PaddleOCRVL(pipeline_version="v1.6")` / `paddleocr doc_parser` | Apache-2.0 | Apache-2.0 | `model.safetensors` 1,917,255,968 bytes | 官方 PaddleOCR-VL 系列文档提供 RTX 3060 调优参数；NVIDIA 官方规格确认 RTX 3060 有 12GB GDDR6 版本。属于官方硬件特定部署指导，不是实测最低显存保证。 |
| 轻档（可选） | LightOnOCR-3-0.8B | 官方 vLLM OpenAI 兼容服务 + `lightonocr` CLI | Apache-2.0 | Apache-2.0 | `model.safetensors` 1,706,030,528 bytes | 未找到官方最低消费级显存声明；全景文档中的 6/8GB 是估算，必须本机实测。 |
| 版面分析依赖 | PP-DocLayoutV2 | PaddleOCR `LayoutDetection` / 完整文档流水线 | Apache-2.0 | Apache-2.0 | 模型仓库存储 213,774,395 bytes，不是运行时显存 | 与 PaddleOCR-VL 完整流水线共同验收。 |

主权重文件采用 BF16。权重文件大小不等于运行时显存；运行时还受 KV cache、图像 token、版面模型、批大小、页面分辨率与并发影响。

## PaddleOCR-VL-1.6

- 官方仓库：https://github.com/PaddlePaddle/PaddleOCR
- 官方模型说明：https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/algorithm/PaddleOCR-VL/PaddleOCR-VL-1.6.en.md
- 官方模型卡：https://modelscope.cn/models/PaddlePaddle/PaddleOCR-VL-1.6
- 官方使用教程：https://www.paddleocr.ai/latest/en/version3.x/pipeline_usage/PaddleOCR-VL.html
- 版面模型卡：https://modelscope.cn/models/PaddlePaddle/PP-DocLayoutV2

完整能力需要版面分析与 VLM 识别协同。单独的 Transformers / vLLM VLM 识别不等价于官方页面级流水线。首版适配层使用官方 `PaddleOCRVL`，读取官方 `save_to_json` / `save_to_markdown` 结果，不依赖未公开内部字段。

### 用户显式配置

以下命令会安装推理依赖；模型下载必须由用户在官方模型卡中另行决定并执行：

```powershell
python -m venv .venv-real
.venv-real\Scripts\python -m pip install paddlepaddle-gpu==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu129/
.venv-real\Scripts\python -m pip install -U "paddleocr[doc-parser]>=3.6.0"
```

Windows 原生 GPU 路线已在本机验证通过，但有两条硬约束：

1. **GPU 架构**：`paddlepaddle-gpu==3.2.1`（cu126）的 Windows 轮子只含 sm_75 / 80 / 86 / 89，RTX 50 系（sm_120）会报 `RuntimeError: Unsupported GPU architecture`。官方安装表要求 Blackwell sm_120 使用 CUDA 12.9 / 13.0 构建，实测改用 **3.3.1（cu129）** 后 `run_check` 通过。
2. **DLL 冲突**：不要在装有 torch 的环境里继承 site-packages。torch 2.11 自带 cuDNN 9.19，paddle 3.3.1 cu129 依赖 cuDNN 9.9，同名 DLL 会触发 `WinError 127`。PaddleOCR-VL 的本地 VLM 是 Paddle 原生实现（`PaddleOCRVLForConditionalGeneration`），不需要 torch。
3. **模型名**：v1.6 流水线默认版面模型为 `PP-DocLayoutV3`；传入 `PP-DocLayoutV2` 目录时必须同时传 `layout_detection_model_name="PP-DocLayoutV2"`，否则 `Model name mismatch`。适配层从目录元数据自动读取名称。

PP-DocLayoutV2 官方模型卡仍建议 WSL 或 Docker；本机实测说明 Windows 原生在满足上述条件时可用，但不替代官方支持矩阵。

```bash
export DOCSCAN_PADDLE_LAYOUT_DIR="/path/to/PP-DocLayoutV2"
export DOCSCAN_PADDLE_VLM_DIR="/path/to/PaddleOCR-VL-1.6"
export DOCSCAN_PADDLE_DEVICE="gpu"
```

两个目录必须显式设置，避免官方流水线在目录为空时自动下载。首版关闭方向分类与文档矫正，只启用版面检测和 VLM 识别。

## 本机实测（2026-11-25）

环境：Windows 11、Python 3.12.10、项目内 `.venv-real`（不继承系统 site-packages）、paddlepaddle-gpu 3.3.1（cu129）、paddleocr 3.7.0、paddlex 3.7.2、NVIDIA RTX 5070 Ti Laptop 12GB（sm_120，驱动 621.24 / CUDA UMD 13.5）。GPU 加载前空闲 11,944 MiB。

| 项 | 值 |
|---|---|
| 下载工具 / endpoint | ModelScope SDK `snapshot_download`（`https://modelscope.cn`） |
| 下载日期 | 2026-11-25 |
| PaddleOCR-VL-1.6 目录 | 20 个文件，1,930,469,507 bytes |
| `model.safetensors` | 1,917,255,968 bytes，SHA256 `85a479d506a11e724e7285d395c551be69f41dbc16b6342d3cacfb189aed71db` |
| PP-DocLayoutV2 目录 | 6 个文件，213,774,395 bytes |
| `inference.pdiparams` | 212,170,944 bytes，SHA256 `45404a84c9fdf91d7bbc94bd47ac4c03649bda84167de04c62bff4726657869a` |
| 样本 | 原创中文 A4 文档 PNG，1654×2339 / 200 DPI，273,435 bytes，SHA256 `1db7f8af1bbba44fbe998bbd535bc938c41496d97ced8af54e9ab13cbc74a68f` |
| 流水线 | `PaddleOCRVL(pipeline_version="v1.6", use_doc_orientation_classify=False, use_doc_unwarping=False, use_layout_detection=True)`，batch 1 |
| 精度 | 版面 FP32 静态图；VLM **BF16**（`DocVLMLocalPredictor.dtype` 实测） |
| 加载 / 推理 | 11.702 s / 20.919 s（同一进程三次运行 11.8–20.9 s） |
| 峰值显存 | **8,786 MiB**（`nvidia-smi` 0.5 s 采样） |
| 输出 | 11 个版面块（7 text、1 doc_title、1 paragraph_title、1 table、1 vision_footnote），Markdown 1,978 字符 |
| API 验收 | 服务 `READY` → `POST /api/tasks` 202 → `SUCCEEDED` 37.764 s；Markdown 2,942 bytes、JSON 20,367 bytes；1 个 5×4 表格，无 `unparsed` |

权重清单与逐文件 SHA256 落盘于 `models/weights-manifest.json`（被 `.gitignore` 忽略，不入库）。


- 官方仓库：https://github.com/lightonai/LightOnOCR
- 官方模型卡：https://modelscope.cn/models/lightonai/LightOnOCR-3-0.8B

官方仓库 vLLM extra 固定 vLLM 0.30.0、Transformers 5.16.1，并提示 Transformers 5.17 会破坏 1B 模型在 vLLM 0.30.0 上的兼容性，vLLM 0.27.1 会循环。不要用最新版随意替换。

以下为官方快速开始的等价服务命令；执行后 vLLM 可能按用户配置下载模型，因此本轮未执行：

```bash
vllm serve lightonai/LightOnOCR-3-0.8B \
  --limit-mm-per-prompt '{"image": 1}' \
  --max-model-len 18000 \
  --mm-processor-cache-gb 0 \
  --no-enable-prefix-caching \
  --port 8010
```

应用默认连接：

```bash
export DOCSCAN_LIGHTON_BASE_URL="http://127.0.0.1:8010/v1"
export DOCSCAN_LIGHTON_MODEL="lightonai/LightOnOCR-3-0.8B"
```

R5-A（2026-11-25）已补本地回环假服务契约测试：成功、空结果、HTTP 500、GET / POST 重定向拒绝、失败后调用方重试成功，以及 vLLM 未启动时适配层与任务层均为 `NOT_READY`、不生成识别文本。本机未启动 vLLM，也未下载轻档权重；真实 LightOnOCR 推理链路仍未验收。

只接受字面回环 IP，拒绝远程地址、URL 凭据和重定向，避免把本地文档发送到云 OCR。Windows 原生 vLLM 支持不能假定；按官方依赖矩阵选择 WSL2 / Linux 或兼容环境。

输出使用 grounding 模式：

```text
![label](x1,y1,x2,y2) text
```

坐标归一化到 0–1000。应用将标签、内容和边界框分离，Markdown 不保留伪造图片地址，JSON 保存归一化到页面 0–1 的边界框。

## 后续候选

### LightOnOCR-3-4B

- 官方模型卡：https://modelscope.cn/models/lightonai/LightOnOCR-3-4B
- 代码与权重许可：Apache-2.0。
- 主权重：9,078,620,536 bytes，BF16。
- 官方最低消费级显存：未找到。全景文档的 12/16GB 是估算，当前不默认启用。

### DeepSeek-OCR

- 官方仓库：https://github.com/deepseek-ai/DeepSeek-OCR
- 代码许可：MIT。
- 官方环境为 CUDA 11.8+、Torch 2.6.0、Python 3.12.9、vLLM 0.8.5、flash-attn 2.7.3，PDF 性能示例基于 A100-40G。
- 本轮未独立核清模型权重许可，且 Windows 依赖更重，因此不进入首版。

## 显存证据边界

1. **本机实测**：RTX 5070 Ti Laptop 12GB 单页 1654×2339，峰值 8,786 MiB。属于单机单样本观测，不是最低显存承诺。
2. **官方实测最低显存**：本轮未获得，不填写虚构值。
3. **官方硬件调优**：PaddleOCR-VL 系列（含 1.6）文档给出 RTX 3060 的 vLLM / FastDeploy 参数；NVIDIA 官方规格确认该型号有 12GB 版本。它不是“所有 12GB 系统一定足够”的承诺，也不证明 8GB 版本可运行。
4. **官方吞吐**：LightOnOCR 论文的 H100 80GB 效率表、PaddleOCR-VL-1.5 的 A100 吞吐表均不能外推消费级显存。
5. **估算**：全景文档中的 6/8/12/16GB 分档只作为待测参考。
6. **镜像体积**：PaddleOCR 的 Docker 镜像约 8GB、离线镜像约 10GB 是磁盘镜像大小，不是显存。

## 待补验收

已完成：中文双栏页 + 4 列 5 行表格 + 英文行的单页样本。仍未覆盖：多页 PDF、倾斜 / 低质扫描、手写体、古籍、公式、复杂合并单元格与空白页；8GB 及其他 GPU 型号未测。状态从 `MODEL_TESTED` 扩展到更广样本前，不改写为 `CODE_READY_MODEL_UNTESTED` 或全面通过。
