# ADR：DocScan-Swift CLI 适配与调用边界

- 状态：已接受（2026-11-26）
- 范围：CLI 全局命令、P0–P4 子命令族、常驻服务复用、双引擎边界、更新路线另见 `docs/UPDATE_ROUTE.md`
- 约束：只改本仓；主环境锁与已发布 Release 资产不动；每阶段独立提交。

## 1. 功能盘点（动手前复核，不照抄调研报告）

### 1.1 现有 HTTP 面

实测 `create_app().routes` 共 16 条，其中应用自有 11 条路由 + 1 个静态挂载，FastAPI 自动生成 4 条文档路由：

| 方法 | 路径 | CLI 映射 |
|---|---|---|
| GET | `/api/health` | `system health` |
| GET | `/api/models` | `models list` / `model status` |
| POST | `/api/inspect` | `inspect` |
| POST | `/api/tasks` | `tasks submit` |
| GET | `/api/tasks` | `tasks list` |
| GET | `/api/tasks/{id}` | `tasks get` |
| POST | `/api/tasks/{id}/cancel` | `tasks cancel` |
| POST | `/api/tasks/{id}/retry` | `tasks retry` |
| GET | `/api/tasks/{id}/pages/{i}/image` | `pages image` |
| GET | `/api/tasks/{id}/download/{fmt}` | `download` |
| GET | `/` + `/static` | 桌面 WebView，不属于 CLI |

无 `/v1`；中间件做上传体积、跨源写入拒绝，未发现 CSRF cookie 握手（S3 以实测为准）。

### 1.2 引擎与数据

- `complex` → `PaddleAdapter`：本地 PP-DocLayoutV2 + PaddleOCR-VL-1.6，进程内缓存 `_pipeline`；**权重不入包**，靠 `DOCSCAN_MODELS_DIR` 映射到 `%LOCALAPPDATA%\DocScan-Swift\models`。
- `light` → `LightOnAdapter`：只连接字面回环 `http://127.0.0.1:8010/v1` 的 OpenAI 兼容 vLLM；应用不启动、不下载该服务。
- `TaskManager` 已是 service layer：单线程线程池、`create/get/list/wait/cancel/retry/page_path/result_path`；CLI 不得绕过它直接调 adapter。
- 原 `docscan_swift/__main__.py` 只有 `--port` / `--check`，是服务启动器，**不是产品 CLI**。

## 2. 决策

### D1：命令名与安装位置

统一使用 **`docscan`**（不提供 `docscan-swift` 别名，避免双名漂移）。安装后 shim 位于 `%LOCALAPPDATA%\Programs\DocScan-Swift\docscan.cmd`，注册到 HKCU `Environment\Path`。CLI 源码放在 `docscan_swift/cli*.py`，而不是新建 `app/integrated_app/`——本仓 staging 白名单已包含 `docscan_swift/`，无需改打包脚本即可随包分发。

### D2：双模式混合 + JSON 输出

- 默认直调 service layer，行为不依赖桌面壳是否运行；
- `--server URL` / `DOCSCAN_CLI_SERVER` / 端口文件命中时，`inspect`、`tasks`、`batch` 走 HTTP 复用常驻服务（S3）；其余命令恒直调；
- `--no-remote` 强制直调；任何远端异常都回落直调，行为不退化；
- 输出契约：`Result(success, data, error, command)` + Human/JSON 双渲染，`--json` 预提取任意位置生效，stdout 隔离后严格 `json.loads` 通过；退出码 0/1/2/3。

### D3：跨进程任务状态

`TaskManager` 默认只在内存维护任务。CLI 每条命令独立进程，因此：

1. 任务元数据落 `<data_dir>/tasks/<id>/task.json`，`tasks get/list` 从磁盘读，不依赖创建任务的进程是否还在；
2. `tasks submit` 默认 `--wait` 到终态；`--no-wait` 返回后立即退出，产物由后台线程继续写；
3. `tasks cancel` 写 `<task_dir>/cancel.flag`；`TaskManager._check_cancel` 轮询该标志，使跨进程取消真正生效；
4. `tasks retry` 从磁盘读输入重新提交，沿用 `retry_of` / `attempt` 语义；每任务最多一笔重试由磁盘子任务元数据判定；
5. `pages image` / `download` 直接按任务目录读文件，落到固定 `output/`，不再散落临时目录。

### D4：双引擎边界与回落

- 模型 id 必须严格匹配 `models.json`；未知 id 在 0 秒返回 `USAGE_ERROR`（退出码 2），文案给出正确示例，不静默走默认模型；
- 缺权重 / 外部 vLLM 未启动 → `NOT_READY`（退出码 3），错误详情带环境变量名与模型放置指南路径；
- **不做隐式跨引擎回落**：`light` 与 `complex` 的质量、显存与依赖边界不同，静默换引擎会改变任务语义；显式提供 `--allow-fallback` 时，`light` 未就绪才回落到 `complex`，并在结果里标记 `engine_fallback`；
- S3 的“回落”指 HTTP 服务不可用时回落**同一引擎的直调**，不是跨引擎。

### D5：每阶段取舍

| 阶段 | 决策 |
|---|---|
| P0 | 先立 Result 输出契约与退出码，第一批 `inspect` / `models list` / `system config` 走 service layer；脚本直跑注入 `sys.path` 兜底。 |
| P1 | 补全 `tasks` / `pages` / `download`，产物固定 `output/`；任务状态机按 D3 跨进程可查。 |
| P2 | `models show` / `engines list` / `batch resume` + CLI logging；异常统一收口，不允许静默吞 traceback（`--verbose` 写 stderr）。 |
| P3 | `model load/status` 运维；空参数先判，规避 `abspath("")` 误读当前目录。 |
| P4 | `serve` + `system health/gpu/config`；配置递归脱敏，外部服务地址与任何 token/凭据字段名不进 JSON。 |
| S3 | 端口文件写在 `data_dir/.server_port`（`.gitignore` 忽略）；探测 2 秒；6 种远端异常路径全部回落直调。 |
| S4 | 优先查分派表与零校验；环境问题写入文档，不动主环境锁；真实多页 PDF 与显存数据以命令输出为准。 |
| U | 单一完整包路线：官网与客户端检查更新共用同一个 NSIS exe；自写安装包不认 `/ARGS`，用 `/RELAUNCH` 补第 7 步自动重启。 |

## 3. 风险与不做的事

- 不把 `data/`、`models/` 打进安装包；CLI 与桌面壳共享 `DOCSCAN_DATA_DIR` / `DOCSCAN_MODELS_DIR`。
- 不把外部 vLLM 凭据写进配置 JSON；`validate_loopback_url` 已禁止 URL 中带 userinfo。
- `model load` 不跨命令保持——这是 S3 复用常驻服务存在的理由。
- OCR 质量类问题先由人眼/业务方定性，数值仅作回归证据。
