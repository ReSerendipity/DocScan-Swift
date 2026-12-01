# 输入输出契约

本文定义 DocScan-Swift 的文件输入、任务状态、Markdown / JSON 输出、批量清单和适配层边界。实现以 `docscan_swift/` 源码为准；本文不承诺尚未实现的页级恢复能力。

## 1. 文件输入

| 项目 | 契约 | 默认值 / 环境变量 |
|---|---|---|
| 格式 | 按文件签名识别 PNG、JPEG、PDF，不信任扩展名 | — |
| 上传大小 | 单文件不超过上限 | 50 MiB，`DOCSCAN_MAX_UPLOAD_MB` |
| PDF 页数 | 1–上限页 | 100，`DOCSCAN_MAX_PAGES` |
| 图像像素 | 宽高均大于 0，像素数不超过上限 | 40,000,000，`DOCSCAN_MAX_IMAGE_PIXELS` |
| 图像长边 | 渲染后长边不超过上限 | 2400，`DOCSCAN_MAX_IMAGE_EDGE` |
| PDF DPI | 72–300；超出像素/长边限制时自动降低并记录实际 DPI | 160，`DOCSCAN_RENDER_DPI` |
| 长页分段 | 超过段高时纵向重叠分段 | 段高 2200、重叠 160；`DOCSCAN_SEGMENT_HEIGHT` / `DOCSCAN_SEGMENT_OVERLAP` |
| 语言提示 | 去除首尾空白后最多 64 字符 | 空字符串 |
| 模型 | `complex` 或 `light` | `complex` |

PDF 渲染使用白色背景；图片会应用 EXIF 方向并转为 RGB。纯白页标记为 `is_blank=true`，不调用模型，页状态为 `EMPTY`。

## 2. 任务与页面状态

任务状态：

- 活动态：`QUEUED`、`RUNNING`、`CANCEL_REQUESTED`。
- 终态：`SUCCEEDED`、`FAILED`、`CANCELLED`、`NOT_READY`。
- 取消与超时只在页面或分段边界检查；已经进入同步模型调用后，不能安全强杀。
- 当前实现中，任一页渲染或 OCR 失败会使整个任务进入 `FAILED`；已成功的页不会单独导出，重试会从头处理整个文档。

页面状态：

- `PENDING` / `RUNNING`：尚未完成。
- `SUCCEEDED`：页内有 Markdown 或版面块。
- `EMPTY`：模型或空白页检测未产生内容。
- `FAILED` / `CANCELLED` / `NOT_READY`：未产生该页识别结果。

## 3. JSON 输出

文件名为 `result.json`，顶层字段固定为：

```json
{
  "schema_version": "1.0",
  "generated_at": "2026-11-28T00:00:00+00:00",
  "task": {},
  "document": {
    "page_count": 2,
    "pages": []
  },
  "combined_markdown": "<!-- Page 1 -->\n\n..."
}
```

`task` 包含 `id`、`source_name`、`media_type`、`model`、`model_label`、`language_hint`、`render_dpi`、`segment_long_pages`、`attempt`、`retry_of`、`created_at`、`finished_at`。

每个页面对象包含：

| 字段 | 含义 |
|---|---|
| `page_index` / `page_number` | 从 0 开始的页索引 / 从 1 开始的页码 |
| `status` | 页面状态 |
| `image_url` | API 页面 PNG 地址；CLI 直调结果中也保留该字段 |
| `width` / `height` | 实际渲染像素尺寸 |
| `source_width` / `source_height` | PDF 原始点尺寸；图片为归一化后像素尺寸 |
| `effective_dpi` | PDF 实际 DPI；图片为 `null` |
| `is_blank` | 是否纯白页 |
| `markdown` | 该页 Markdown |
| `blocks` | 版面块数组 |
| `tables` | 结构化表格数组 |
| `segments` | 长页分段边界与块归属 |
| `warnings` | 降 DPI、分段、表格未解析等警告 |

版面块字段为 `id`、`order`、`segment_index`、`label`、`content`、`bbox`。`bbox` 为相对整页的 `[x1, y1, x2, y2]`，范围 0–1；缺失或非法坐标为 `null`。

表格字段为 `id`、`page_index`、`block_id`、`bbox`、`format`、`parse_status`、`rows`、`grid`，无法解析时保留 `raw`。`rows` 保留 `rowspan` / `colspan`；`grid` 使用单元格索引，`-1` 表示空洞，不把合并单元格拍平。

## 4. Markdown 输出

文件名为 `result.md`，内容等于 JSON 的 `combined_markdown`。有内容的页前添加 `<!-- Page N -->`；空白页不产生分页注释。表格 HTML、公式文本和版面顺序取决于适配器返回结果，应用不会补造识别文本。

## 5. 批量清单

命令：

```bash
docscan batch run <文件或目录...> --manifest output/batch.json --model complex -o output/batch-results --json
```

目录只扫描一层，扩展名筛选为 `.png` / `.jpg` / `.jpeg` / `.pdf`。相同输入路径去重；相同内容且处理参数相同的文档共用清单条目。

清单顶层字段：

```json
{
  "schema_version": "1.0",
  "created_at": "...",
  "updated_at": "...",
  "options": {
    "model": "complex",
    "language_hint": "",
    "render_dpi": 160,
    "segment_long_pages": true
  },
  "entries": []
}
```

每个条目包含 `identity`、`source`、`source_name`、`source_sha256`、`size_bytes`、`media_type`、`status`、`attempts`、`task_id`、`updated_at`；成功时另有 `artifacts`，失败时另有 `error`。

`identity = SHA256(规范化 options JSON + NUL + SHA256(输入字节))`。续跑规则：

- `SUCCEEDED` / `SKIPPED` 且产物仍存在：跳过，不调用模型。
- 清单为 `RUNNING`、磁盘任务已 `SUCCEEDED`：接管已有结果并跳过。
- 其他可恢复状态：以新任务重试，`attempts` 加一。
- `NOT_READY`：停止整批，不生成伪造结果。
- 输入内容变化：创建新条目，不覆盖旧条目。

批量恢复粒度是**文档级**，不是页级。不要并发运行同一个清单；中断后重新执行同一命令即可续跑。导出文件使用任务 ID 命名，已有同路径但内容不同的文件会报错，不覆盖。

## 6. 适配层边界

`OCRAdapter` 只有两个能力：

- `status() -> ModelStatus`：探测本地模型目录或字面回环服务，不下载权重。
- `recognize(image_path, options) -> OCRResult`：输入本地 PNG，输出 Markdown、版面块、坐标空间和可选原始结果。

`LightOnAdapter` 只允许 `http` + 字面回环 IP，禁止 userinfo、query、fragment 和重定向，并禁用环境代理。`PaddleAdapter` 只读取本地模型目录，在 `data_dir` 下的临时目录导出官方结果后删除临时目录。适配器不得把文档发送给第三方云服务。

## 7. API 与 CLI

API 路由定义在 `docscan_swift/api.py`：`/api/health`、`/api/models`、`/api/inspect`、`/api/tasks` 及任务详情、取消、重试、页面图片、Markdown / JSON 下载。服务绑定 `127.0.0.1`，仅接受 `127.0.0.1` / `localhost` / `::1` 的 Host；跨源写请求返回 403。

CLI 退出码：`0` 成功、`1` 运行时或批量失败、`2` 用法错误、`3` 模型未就绪。`--json` 时 stdout 只有一行严格 JSON。
