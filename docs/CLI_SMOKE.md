# CLI 复用与真实 OCR 冒烟记录（2026-11-26/27）

本文记录命令输出与退出码，不替代测试断言。

## 1. S3 常驻服务复用（fake adapter，2 秒人工首载延迟）

测量条件：同一张 120×80 PNG；fake adapter 首次 `recognize()` 睡 2 秒模拟模型加载；常驻服务先用一次 HTTP 预热；直调每次新建 adapter。

| 调用 | 墙钟 |
|---|---|
| HTTP 预热（常驻服务首次加载） | 2.120 s |
| 直调 `submit_task_sync`（新进程语义，重新加载） | 2.074 s |
| HTTP 第二次调用（复用常驻服务） | 0.294 s |

加载证据：`resident_load_count=1`，`resident_auto_load_logs=["自动加载模型"]`——第二次 HTTP 调用没有再次加载。

降级路径：服务不可用 / 版本不符 / 端点缺失（404）/ 响应非 JSON / 超时 / 认证失败（403）统一抛 `RemoteUnavailable` 并回落同引擎直调；`--no-remote` 完全跳过服务发现。

## 2. S4 真实双页 PDF OCR

- 输入：本地生成 2 页 1240×1754 PDF（每页标题、两行英文、6 行 2 列表格），207,365 字节。
- 命令（退出码 0）：

```bash
DOCSCAN_PADDLE_LAYOUT_DIR=<repo>/models/PP-DocLayoutV2 \
DOCSCAN_PADDLE_VLM_DIR=<repo>/models/PaddleOCR-VL-1.6 \
DOCSCAN_PADDLE_DEVICE=gpu \
DOCSCAN_DATA_DIR=<tmp>/s4-smoke-data \
<repo>/.venv-real/Scripts/python.exe <repo>/docscan_swift/cli.py \
  tasks submit real-two-page.pdf --model complex --no-remote --json --verbose \
  -o <tmp>/s4-smoke-output
```

- 实测：`EXIT=0`，`WALL_MS=75497`（75.5 s），峰值显存 `9801 MiB`，`模型首次加载` 日志计数 `1`。
- 结果：2 页均 `SUCCEEDED`；每页 3 个版面块、1 个表格；Markdown 共 2,194 字符；12 个 `value-<page>-<row>` 单元格全部出现，`unparsed=0`。
- 产物：`result.md` / `result.json` 已导出到 `--output-dir`（文件名带任务 id）。
- 环境：RTX 5070 Ti Laptop 12GB（12,227 MiB），驱动 621.40；Paddle 3.3.1（cu129），`is_compiled_with_cuda()=True`，`device_count=1`，`torch_present=False`。
- 模型名解析：`PP-DocLayoutV2` / `PaddleOCR-VL-1.6-0.9B` 均与本地 `config.json` 一致，无 `Model name mismatch`。
- 未覆盖：**8GB 显卡**与真实多页扫描质量的人工业务定性；8GB 不作承诺。
