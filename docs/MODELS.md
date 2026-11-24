# 模型清单、许可与显存口径

核查日期：2026-11-24。本文档区分代码许可、权重许可、权重文件体积、运行时显存与官方部署指导。

## 共同原则

- 本项目外壳代码采用 Apache-2.0；该许可不覆盖上游代码或模型权重。
- 仓库不包含任何模型权重、LoRA、VAE、数据集或大型运行时，也不随安装包分发权重。
- 应用不会自动下载模型。LightOnOCR 只连接用户显式启动的回环服务；PaddleOCR 只接受显式本地模型目录。
- 无权重或无推理依赖时显示 `NOT_READY`，不生成伪造 OCR 文本。
- 当前真实 OCR 未执行：本轮没有下载权重，也没有运行 PaddleOCR、vLLM 或模型推理。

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

```bash
python -m pip install paddlepaddle-gpu==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
python -m pip install -U "paddleocr[doc-parser]>=3.6.0"
```

Windows 上 PP-DocLayoutV2 官方模型卡明确建议 WSL 或 Docker。应用本身可在 Windows 运行开发模式；真实 PaddleOCR-VL 验收应优先在 WSL2 / 官方支持环境进行。

```bash
export DOCULENS_PADDLE_LAYOUT_DIR="/path/to/PP-DocLayoutV2"
export DOCULENS_PADDLE_VLM_DIR="/path/to/PaddleOCR-VL-1.6"
export DOCULENS_PADDLE_DEVICE="gpu"
```

两个目录必须显式设置，避免官方流水线在目录为空时自动下载。首版关闭方向分类与文档矫正，只启用版面检测和 VLM 识别。

## LightOnOCR-3-0.8B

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
export DOCULENS_LIGHTON_BASE_URL="http://127.0.0.1:8010/v1"
export DOCULENS_LIGHTON_MODEL="lightonai/LightOnOCR-3-0.8B"
```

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

1. **官方实测最低显存**：本轮未获得，不填写虚构值。
2. **官方硬件调优**：PaddleOCR-VL 系列（含 1.6）文档给出 RTX 3060 的 vLLM / FastDeploy 参数；NVIDIA 官方规格确认该型号有 12GB 版本。它不是“所有 12GB 系统一定足够”的承诺，也不证明 8GB 版本可运行。
3. **官方吞吐**：LightOnOCR 论文的 H100 80GB 效率表、PaddleOCR-VL-1.5 的 A100 吞吐表均不能外推消费级显存。
4. **估算**：全景文档中的 6/8/12/16GB 分档只作为待测参考。
5. **镜像体积**：PaddleOCR 的 Docker 镜像约 8GB、离线镜像约 10GB 是磁盘镜像大小，不是显存。

## 下一轮真机验收

用户授权后，记录权重 SHA-256、Python / CUDA / PaddleOCR / vLLM 版本、GPU 型号与显存、页面尺寸、峰值显存、耗时和输出文件。至少覆盖中文扫描页、多栏页、复杂表格、公式、空白页与长页；未完成前状态保持 `CODE_READY_MODEL_UNTESTED`。
