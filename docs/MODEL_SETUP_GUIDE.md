# 安装版模型放置指南

DocScan-Swift 安装包**不携带权重**。安装后应用可正常启动，但识别模型为 `NOT_READY`；把官方模型目录放到下列位置后，点工作台「刷新模型状态」即可变为 `READY`。

## 放置位置

| 模型 | 放置目录（安装态） | 就位判据 |
| --- | --- | --- |
| PaddleOCR-VL-1.6（复杂版面，默认） | `%LOCALAPPDATA%\DocScan-Swift\models\PaddleOCR-VL-1.6` | 目录内存在 `model.safetensors` 与 `config.json` |
| PP-DocLayoutV2（版面检测） | `%LOCALAPPDATA%\DocScan-Swift\models\PP-DocLayoutV2` | 目录内存在 `inference.pdiparams` / `config.json` |

- 中文路径可用；不要把两个模型放进同一个目录。
- 应用启动时自动把上述路径注入 `DOCSCAN_PADDLE_VLM_DIR` / `DOCSCAN_PADDLE_LAYOUT_DIR`；如已在系统环境显式设置同名变量，则以环境变量为准。
- 可用壳加载页的「打开模型目录」按钮定位实际目录。
- 权重来源、许可、SHA256 与显存口径见 `docs/MODELS.md`；官方模型卡：
  - <https://modelscope.cn/models/PaddlePaddle/PaddleOCR-VL-1.6>
  - <https://modelscope.cn/models/PaddlePaddle/PP-DocLayoutV2>

## 轻档 LightOnOCR（可选）

轻档不读本地权重目录，而是连接用户自行启动的回环 vLLM OpenAI 兼容服务（默认 `http://127.0.0.1:8010/v1`）。服务未启动时该项保持 `NOT_READY`，应用不会自动下载权重或启动服务。

## 缺模型时的行为

- 服务与页面照常启动，导入/预览可用。
- 「开始识别」按钮不可用；任务不会进入推理，不生成伪造文本。
- 上传后任务状态为 `NOT_READY`，并显示缺失模型说明。

## 开发态

桌面壳开发态（`scripts/desktop_launch.py`）默认读取 `<repo>\models\PaddleOCR-VL-1.6` 与 `<repo>\models\PP-DocLayoutV2`；`python -m docscan_swift` 直跑需显式设置 `DOCSCAN_PADDLE_VLM_DIR` / `DOCSCAN_PADDLE_LAYOUT_DIR`。`models/` 已被 `.gitignore` 忽略，不入库。
