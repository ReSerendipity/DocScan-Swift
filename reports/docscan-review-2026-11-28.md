# DocScan-Swift 代码审查、批量续跑、安全审计与结构报告

日期：2026-11-28  
基线：`main@ec1c910`，25 次提交，审查开始时工作树干净。  
范围：只读审查 + 文档级批量续跑 + 三项安全加固 + 契约/质量文档；未 push、未删除或改写用户数据、未下载模型权重、未生成 UI 或截图。

## 1. 结论摘要

1. **真实链路已具备逐页渲染、表格结构化和任务取消/重试，但尚不具备“失败页跳过 + 页级续跑”。** PDF 任一页渲染失败会终止整个文档；OCR 任一页失败会把任务置为 `FAILED`；重试从原文件重新处理全部页。证据：`docscan_swift/documents.py:285-309`、`docscan_swift/tasks.py:371-416`、`docscan_swift/tasks.py:447-461`、`docscan_swift/tasks.py:233-256`。
2. **版面质量不能判为整体通过。** 真实双页样本的页数、渲染尺寸、5×4 表格和 7 个关键数值通过，但 JSON 保留的中文标题在 Markdown 中丢失，说明官方 Markdown 与结构化块顺序仍不一致。证据：`results/boundary-real-20261126-docscan-resume/summary.json:181-267`、`results/boundary-real-20261126-docscan-resume/task-a/result.json:31`、`results/boundary-real-20261126-docscan-resume/task-a/result.md:3`、`results/boundary-real-20261126-docscan-resume/task-a/content-checks.json:33`。
3. **回环地址校验本身能拒绝域名和非回环 IP，但原实现可被环境代理绕过。** 已禁用 `urllib` 默认代理；修复后本地探针为代理命中 0、模型命中 2。证据：`docscan_swift/adapters/lighton.py:23-37`、`docscan_swift/adapters/lighton.py:52`。
4. **API 原实现不校验 Host，存在 DNS rebinding 读取任务列表的风险。** 已增加 `TrustedHostMiddleware`；非信任 Host 返回 400，信任 Host 返回 200。证据：`docscan_swift/api.py:39`。
5. **新增文档级批量编排与断点续跑。** 使用输入 SHA-256 + 引擎/参数作为身份，已完成文档跳过，失败文档重试，清单中断后可接管已成功任务。证据：`docscan_swift/batch.py:95`、`docscan_swift/batch.py:155-160`、`docscan_swift/batch.py:189-217`、`docscan_swift/batch.py:229-271`。
6. **最终自动化验收：`124 passed`；ruff、CLI mypy、compileall、`pip check` 全部通过。** 未运行新的真实模型推理，公式质量仅有确定性契约测试覆盖。

## 2. 代码审查问题清单

严重度口径：P0＝可造成文档泄露或安全边界突破；P1＝核心结果错误、数据丢失风险或主要功能不可用；P2＝质量、可维护性或运维风险。

| ID | 严重度 | 位置 | 问题与原因 | 修法 | 状态 |
|---|---|---|---|---|---|
| C-01 | P0 | `docscan_swift/adapters/lighton.py:52` | `build_opener(_NoRedirect())` 仍安装默认 `ProxyHandler`，会读取 `HTTP_PROXY` / `HTTPS_PROXY`。即使 URL 是字面回环地址，文档 base64 也可能被发往代理，破坏“文档不离开本机”的承诺。 | 显式传入 `ProxyHandler({})`，保留禁止重定向；增加环境代理回归测试。 | **已修复** |
| C-02 | P1 | `docscan_swift/documents.py:285-309` | PDF 在 OCR 前一次性渲染全部页；任一页 `render()` 异常直接抛 `PDFRenderError`，没有失败页骨架、继续渲染或页级重试。 | 失败页记录 `FAILED` 与页号，继续处理其他页；最终返回部分成功状态；仅重试失败页。 | 未改，建议 P1 |
| C-03 | P1 | `docscan_swift/tasks.py:371-416`、`docscan_swift/tasks.py:447-461` | 任一 `adapter.recognize()` 异常会跳出页循环并把整个任务置 `FAILED`；已成功页没有独立产物，重试会重复全部页。 | 页级异常隔离，保留成功页结果；任务终态增加 `PARTIAL` / `SUCCEEDED_WITH_ERRORS`；按页幂等重试。 | 未改，建议 P1 |
| C-04 | P1 | `docscan_swift/adapters/paddle.py:178-207`、`docscan_swift/outputs.py:295-362` | Markdown 与 `parsing_res_list` 来自两条输出路径，应用直接拼接，不校验顺序或内容一致性。真实样本中 JSON 有中文标题而 Markdown 没有。 | 选定唯一权威顺序；输出前做块/Markdown 一致性校验，不一致时降级为结构化块渲染并记录警告。 | 未改，建议 P1 |
| C-05 | P1 | `docscan_swift/cli_service.py:184-197` | CLI 直调重试原来使用 `TERMINAL_STATUSES`，把 `SUCCEEDED` 也视为可重试，可能重复创建任务并浪费模型时间。 | 仅允许 `FAILED` / `CANCELLED` / `NOT_READY`；补成功任务拒绝重试测试。 | **已修复** |
| C-06 | P1 | `docscan_swift/adapters/lighton.py:65-70` | HTTP 错误响应前 2048 字节被写入 `response_excerpt`，可能包含文档内容或服务敏感信息，并进入任务元数据/API/日志。 | 只保留状态码，不保存响应体；补泄露回归断言。 | **已修复** |
| C-07 | P2 | `docscan_swift/documents.py:143-186`、`docscan_swift/outputs.py:362` | 长页重叠分段直接拼接 Markdown，没有跨段去重；边界行可能重复，跨段表格会被拆开。 | 基于重叠区文本/坐标去重；表格跨段合并；无法合并时明确标记 `table_split`。 | 未改 |
| C-08 | P2 | `docscan_swift/outputs.py:224-235` | Markdown 表格解析把每行强制截断到表头列数，超出列数的单元格会被静默丢弃；嵌套表格内容也可能被外层解析器忽略。 | 多列表格保留最长列并补空；嵌套表格单独解析或标记 `unparsed`，禁止静默截断。 | 未改 |
| C-09 | P2 | `docscan_swift/tasks.py:233-256`、`docscan_swift/cli_service.py:473-489` | 原重试是整文档新任务且最多一次；旧 `batch resume` 只扫描终态，崩溃遗留的 `RUNNING` 不会被恢复。 | 短期使用新增 `batch run` 的文档级清单；中期改为页级检查点与指数退避。 | 新批量命令已补；旧命令仍保留 |
| C-10 | P2 | `docscan_swift/documents.py:283-327` | 全部页先渲染并写 PNG，再开始 OCR；大文档首屏前磁盘/内存峰值较高，且渲染阶段取消只能在页边界生效。 | 改为渲染一页、识别一页的流式管线；保留页清单与取消检查点。 | 未改 |
| C-11 | P2 | `docscan_swift/adapters/paddle.py:152-160`、`docscan_swift/cli_service.py:344-378` | Paddle 官方结果临时目录在进程被强杀时可能残留；异步 worker 请求文件保存绝对输入路径，日志保存 stdout/stderr，缺少保留期与路径脱敏。 | 使用应用专属临时前缀和启动时 janitor；只清理可证明归属的目录；日志改为 task/page 关联 ID，路径脱敏并设置保留期。 | 未改，见安全审计 |

## 3. 功能开发：批量文档处理与断点续跑

### 3.1 三条方案与取舍

| 方案 | 做法 | 优点 | 缺点 | 影响面 |
|---|---|---|---|---|
| **A（推荐，已落地）** | 文档级批量编排器 + 持久 JSON 清单，复用现有 `TaskManager` | 不改核心状态机、API、输出 schema；模型可在批内复用；易测试、易回滚 | 恢复粒度是文档，不是页；失败页仍会重跑整篇 | 新增 `batch.py`、CLI 子命令、测试、文档 |
| B | 页级检查点，修改 `TaskManager` / `documents` / 输出聚合 | 避免重复 OCR，支持失败页跳过 | 改动核心状态机、取消/超时/重试语义和 API 返回，回归面大 | 高 |
| C | 独立任务队列与常驻 worker | 适合多机、并发、调度 | 新增服务、锁、监控、升级与运维成本，超出当前需求 | 最高 |

选择 A 的理由：当前最迫切的问题是“批量导入后中断会重复处理”和“没有可恢复清单”，A 用最小改动解决该问题，同时不掩盖 B 的页级需求。

### 3.2 已实现行为

- 新命令：`docscan batch run <文件或目录...> --manifest <json> --model complex -o <dir> --json`，入口见 `docscan_swift/cli.py:135-144`、`docscan_swift/cli.py:355-382`。
- 目录只扫描一层；按文件签名识别，不信任扩展名，见 `docscan_swift/batch.py:32-54`。
- 身份为 `SHA256(规范化 options + NUL + SHA256(输入字节))`，见 `docscan_swift/batch.py:155-160`。
- `SUCCEEDED` / `SKIPPED` 且产物存在时跳过，见 `docscan_swift/batch.py:189-197`。
- 清单残留 `RUNNING` 但磁盘任务已成功时接管结果，不重复推理，见 `docscan_swift/batch.py:199-220`。
- 新任务 ID 先写入清单再等待，避免进程中断后丢失关联，见 `docscan_swift/batch.py:229-252`。
- `NOT_READY` 停止整批且不生成伪造结果，见 `docscan_swift/batch.py:269-271`、`tests/test_batch.py:108-120`。
- 导出文件使用任务 ID 命名；已有同路径但内容不同的文件会报错，不覆盖，见 `docscan_swift/batch.py:66-77`。

### 3.3 版面还原质量对照

详细对照见 `docs/LAYOUT_QUALITY.md`。结论：

- **真实模型归档样本通过项**：2 页顺序、每页 1324×1872 / 160 DPI、5×4 表格解析、7 个关键数值全部出现。证据：`results/boundary-real-20261126-docscan-resume/summary.json:181-267`。
- **真实模型归档样本未通过项**：中文标题在 JSON 中存在、在 Markdown 中缺失。证据：`results/boundary-real-20261126-docscan-resume/task-a/result.json:31`、`results/boundary-real-20261126-docscan-resume/task-a/result.md:3`、`results/boundary-real-20261126-docscan-resume/task-a/content-checks.json:33`。
- **公式**：真实样本不含公式，不能声称真实公式已验收；合成契约测试验证 `$E=mc^2$` 逐字保留且位于表格前，见 `tests/test_batch.py:145-173`。
- **批量等价**：同一固定 OCR 结果经批量编排后，`title → formula → table` 顺序与 2×2 表格网格保持不变，见 `tests/test_batch.py:145-173`。

## 4. 安全审计

### 4.1 “只允许字面回环地址”是否可绕过

**修复前可绕过，根因不是 URL 解析，而是默认代理。** `validate_loopback_url()` 会拒绝域名、非回环 IP、userinfo、query、fragment 和非 HTTP，见 `docscan_swift/adapters/lighton.py:23-37`；重定向也被拒绝，见 `docscan_swift/adapters/lighton.py:18-20`。但默认 `ProxyHandler` 读取环境代理，本地探针曾出现 `proxy_hits=2, model_hits=0`，文档 base64 被代理接收。

**修复后复验：** 显式 `ProxyHandler({})`，见 `docscan_swift/adapters/lighton.py:52`；同一探针为 `proxy_hits=0, model_hits=2`，返回 `model-ok`。回归测试见 `tests/test_adapters.py:158-166`。

### 4.2 风险点与处置

| 风险 | 严重度 | 证据 | 处置 |
|---|---|---|---|
| 环境代理转发回环 OCR 请求 | P0 | `docscan_swift/adapters/lighton.py:52` | **已修复**：禁用代理；新增测试 |
| API 不校验 Host，DNS rebinding 可读任务列表 | P1 | `docscan_swift/api.py:39` | **已修复**：仅允许 `127.0.0.1` / `localhost` / `::1`；测试见 `tests/test_api.py:224-232` |
| HTTP 错误响应体进入任务元数据 | P1 | `docscan_swift/adapters/lighton.py:65-70` | **已修复**：只保留状态码 |
| Paddle 临时结果目录强杀残留 | P2 | `docscan_swift/adapters/paddle.py:152-160` | 建议增加应用专属临时目录、限制 ACL、启动时只清理可证明归属的残留 |
| 异步请求/日志包含绝对路径 | P2 | `docscan_swift/cli_service.py:344-378` | 建议保存相对路径或内容哈希；日志路径脱敏、设置保留期与轮转 |
| 模型加载日志包含模型绝对路径 | P2 | `docscan_swift/adapters/paddle.py:110-115` | 建议日志仅记录 task/model id 和脱敏路径；当前未发现抽样日志包含文档正文 |
| 本机同用户进程可访问无鉴权 API | 边界说明 | `docscan_swift/api.py:78-181` | Host + 回环绑定只防远程/DNS rebinding，不防同用户恶意进程；如需防同用户，应加随机 token 与系统凭据存储 |

**依赖升级：无。** 本轮未改 `requirements.txt`、`requirements-dev.txt`、`pyproject.toml` 或桌面依赖；`pip check` 结果为 `No broken requirements found`。

## 5. 模块树、适配层边界与入口

### 5.1 目录职责树

```text
docscan_swift/
├── __main__.py          本地服务启动器与 --check
├── api.py               FastAPI 回环 API、Host/Origin 边界、静态页面
├── batch.py             文档级批量编排、清单、跳过/接管/续跑
├── cli.py               统一 docscan 命令解析与分发
├── cli_output.py        Result 信封、Human/JSON 输出、退出码
├── cli_remote.py        CLI → 常驻服务 HTTP 客户端
├── cli_service.py       CLI service layer、跨进程任务文件、旧 batch resume
├── config.py            Settings 与环境变量边界
├── documents.py         文件签名、PDF 逐页渲染、EXIF、长页分段
├── errors.py            结构化错误码
├── models.py / models.json  模型清单与许可元数据
├── outputs.py           Markdown/JSON、表格网格、坐标归一化
├── portfile.py          常驻服务端口文件
├── tasks.py             串行任务状态机、取消、超时、重试、结果落盘
├── adapters/
│   ├── base.py          OCRAdapter / OCRResult / Block 契约
│   ├── lighton.py       字面回环 vLLM、禁代理/重定向、grounding 解析
│   └── paddle.py        本地 PaddleOCR-VL、官方结果文件解析
└── web/                 无构建步骤的本地工作台

desktop/src-tauri/src/    Tauri 壳：进程、端口、窗口、健康检查、更新
scripts/                 冒烟、真实推理、桌面 staging/安装包构建
tests/                   单元、API、CLI、更新与批量续跑测试
docs/                    ADR、模型、发布、I/O 契约、版面质量对照
```

### 5.2 适配层边界

- `OCRAdapter` 仅暴露 `status()` 与 `recognize()`，见 `docscan_swift/adapters/base.py:33-42`。
- LightOn 只接受字面回环 HTTP 地址，不启动/下载 vLLM，禁用代理和重定向，见 `docscan_swift/adapters/lighton.py:18-37`、`docscan_swift/adapters/lighton.py:52`。
- Paddle 只读取本地模型目录；官方结果先写 `data_dir` 临时目录，再解析 JSON/Markdown，见 `docscan_swift/adapters/paddle.py:152-207`。
- 业务层只依赖 `OCRResult.markdown` / `blocks` / `coordinate_space`，不直接依赖 Paddle 或 vLLM SDK，见 `docscan_swift/adapters/base.py:16-30`。

### 5.3 关键入口

- 本地服务：`docscan_swift/__main__.py:15-38`。
- API 工厂：`docscan_swift/api.py:22-39`。
- 任务状态机：`docscan_swift/tasks.py:86-95`、`docscan_swift/tasks.py:323-467`。
- CLI：`docscan_swift/cli.py:68-149`、`docscan_swift/cli.py:173-410`。
- 批量：`docscan_swift/batch.py:95-294`。

## 6. 构建、运行与测试命令

### 6.1 Python 开发环境

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m docscan_swift
.venv/Scripts/python -m docscan_swift --check
.venv/Scripts/python -m docscan_swift.cli --help
```

### 6.2 测试与静态检查

```bash
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m ruff check docscan_swift tests
.venv/Scripts/python -m mypy --config-file pyproject.toml docscan_swift/cli.py docscan_swift/cli_output.py docscan_swift/cli_service.py
.venv/Scripts/python -m compileall -q docscan_swift tests
.venv/Scripts/python -m pip check
```

### 6.3 批量处理

```bash
docscan batch run scans/ --manifest output/batch.json --model complex -o output/batch-results --json
# 中断后重复同一命令即可跳过已完成文档并续跑失败文档
```

### 6.4 桌面构建

本轮未执行桌面构建。项目已有入口：

```bash
cd desktop
npm install
npm run tauri build

cd desktop/src-tauri
cargo test
cargo clippy --all-targets -- -D warnings
cargo build --release

powershell -File scripts/build_desktop_bundle.ps1 -Version 0.1.0
```

完整构建脚本会使用本地 `.venv-real` 与已有权重，不负责下载模型；脚本门禁说明见 `scripts/build_desktop_bundle.ps1:3-18`。

## 7. 自测命令与结果

| 命令 / 探针 | 结果 |
|---|---|
| `.venv/Scripts/python -m pytest -q` | **124 passed, 1 warning** |
| `.venv/Scripts/python -m pytest -q tests/test_batch.py tests/test_adapters.py tests/test_api.py tests/test_cli_p1.py` | **38 passed, 1 warning** |
| `.venv/Scripts/python -m pytest -q tests/test_batch.py::test_batch_preserves_layout_order_formula_and_table` | **1 passed** |
| `.venv/Scripts/python -m ruff check docscan_swift tests` | **All checks passed** |
| `.venv/Scripts/python -m mypy ...` | **Success: no issues found in 3 source files** |
| `.venv/Scripts/python -m compileall -q docscan_swift tests` | 通过 |
| `.venv/Scripts/python -m pip check` | **No broken requirements found** |
| 回环代理探针（修复后） | `proxy_hits=0, model_hits=2, result=model-ok` |
| Host 探针（修复后） | 非信任 Host `400`；信任 Host `200` |
| `python -m docscan_swift.cli batch run --help` | 正常退出，参数齐全 |
| `python -m docscan_swift --check` | 正常退出；无权重/无 vLLM 时两引擎均 `NOT_READY` |

基线说明：首次全量测试在改动前为 `112 passed, 1 failed`，失败项为跨进程取消/重试的状态竞争；单独复跑通过。最终全量复跑为 `124 passed`。该基线偶发失败仍建议后续用跨进程锁或消除 CLI 直接改写 `task.json` 的竞争来收口。

## 8. 未验证项与外部状态

- **未验证**：本轮未重新运行真实 PaddleOCR / LightOnOCR 推理；真实公式、倾斜/低质扫描、手写体、古籍和复杂合并单元格没有新的真实模型证据。
- **未验证**：桌面 Tauri 构建、NSIS 安装/卸载、真实 UI 与浏览器交互本轮未执行；没有生成或伪造截图。
- **未验证**：8 GB 显卡、其他 GPU 型号及 Windows 原生 LightOnOCR vLLM 路线没有实跑结论。
- **外部只读发现**：`local/README.internal.md` 在本次交付核对时已存在，不是本任务创建或修改；其中 `local/README.internal.md:17` 提到的 `docscan_swift/app/` 当前不存在，实际 API 入口为 `docscan_swift/api.py:22`。该文件保持原样，未纳入本轮修改。

## 9. Better Harness 证据边界

- 证据包三条 lane 均可用，但 Session lane 的 `eligibleSessions=0`、`selectedSessions=0`，而 lead 汇总声称分析 33 个会话、1760 个候选 episode；两条通道不可调和。
- 因此本报告不把历史编辑数、测试数、长任务数或重复候选当作行为结论，也不声称任何 Harness 资产已被有效使用。
- 当前结论全部来自源码、自动化测试、本地安全探针和仓库内真实模型归档结果。

## 10. 后续建议优先级

1. **P1**：实现页级失败隔离与检查点，替代当前整文档重试；同步定义部分成功终态。
2. **P1**：统一 Paddle Markdown 与结构化块的权威顺序，修复中文标题丢失。
3. **P1**：为跨段表格合并与重叠文本去重建立真实样本回归。
4. **P2**：为临时目录、异步请求和日志增加保留期、脱敏与安全清理。
5. **P2**：把真实公式、复杂合并单元格、倾斜/低质扫描加入质量对照集。
