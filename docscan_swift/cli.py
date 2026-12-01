#!/usr/bin/env python3
"""DocScan-Swift 统一命令行入口。

用法（全局开关可出现在任意位置）::

    docscan models list --json
    docscan --json tasks submit scan.pdf --model complex
    docscan tasks get <id> --json
    docscan inspect scan.pdf
    docscan system config --json

设计：Result 信封 + Human/JSON 双输出 + 语义退出码；默认直调 TaskManager，
S3 起可选复用常驻服务。该模块在安装包里以脚本方式运行，自带 sys.path 兜底。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from docscan_swift.cli_output import (  # noqa: E402
    EXIT_USAGE_ERROR,
    Result,
    begin_json_mode,
    emit,
    end_json_mode,
)

_GLOBAL_VALUE_FLAGS = {"--server", "--data-dir"}
_GLOBAL_BOOL_FLAGS = {"--json", "--no-remote", "--verbose"}


def _extract_global_args(raw: list[str]) -> tuple[list[str], dict[str, Any]]:
    """预提取全局开关，使 --json 等选项在子命令任意位置都生效。"""
    rest: list[str] = []
    found: dict[str, Any] = {}
    index = 0
    while index < len(raw):
        item = raw[index]
        if item in _GLOBAL_BOOL_FLAGS:
            found[item] = True
            index += 1
            continue
        if item in _GLOBAL_VALUE_FLAGS:
            if index + 1 >= len(raw):
                raise ValueError(f"{item} 缺少取值")
            found[item] = raw[index + 1]
            index += 2
            continue
        name, separator, inline = item.partition("=")
        if separator and name in _GLOBAL_VALUE_FLAGS:
            found[name] = inline
            index += 1
            continue
        rest.append(item)
        index += 1
    return rest, found


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docscan",
        description="DocScan-Swift CLI：本地 OCR 与文档解析（全局开关：--json/--server/--data-dir/--no-remote）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="只检查文件签名、页数与尺寸，不创建任务")
    p_inspect.add_argument("file", help="PNG / JPEG / PDF 文件路径")

    p_tasks = sub.add_parser("tasks", help="识别任务提交与状态机")
    tasks_sub = p_tasks.add_subparsers(dest="action", required=True)
    p_submit = tasks_sub.add_parser("submit", help="提交识别任务")
    p_submit.add_argument("file", help="PNG / JPEG / PDF 文件路径")
    p_submit.add_argument("--model", default=None, help="模型 id：complex / light（默认清单 default_model）")
    p_submit.add_argument("--language", default="", help="语言提示（≤64 字符）")
    p_submit.add_argument("--dpi", type=int, default=None, help="PDF 渲染 DPI（72-300）")
    p_submit.add_argument("--no-segment", action="store_true", help="关闭长页纵向分段")
    p_submit.add_argument(
        "--wait", action=argparse.BooleanOptionalAction, default=True,
        help="等待任务进入终态（默认等待，--no-wait 立即返回）",
    )
    p_submit.add_argument("--timeout", type=float, default=1800.0, help="--wait 的最长等待秒数")
    p_submit.add_argument("-o", "--output-dir", default="output", help="产物落盘目录（默认 output/）")
    p_submit.add_argument(
        "--allow-fallback",
        action="store_true",
        help="light 未就绪时显式回落到 complex（默认不跨引擎回落）",
    )
    tasks_sub.add_parser("list", help="列出最近任务（读取任务元数据）").add_argument(
        "--limit", type=int, default=20
    )
    tasks_sub.add_parser("get", help="查询单个任务").add_argument("task_id")
    tasks_sub.add_parser("cancel", help="跨进程请求取消任务").add_argument("task_id")
    tasks_sub.add_parser("retry", help="对失败/取消任务发起一次重试").add_argument("task_id")
    tasks_sub.add_parser("_worker", help=argparse.SUPPRESS).add_argument("request")

    p_pages = sub.add_parser("pages", help="页面产物")
    pages_sub = p_pages.add_subparsers(dest="action", required=True)
    p_page_image = pages_sub.add_parser("image", help="导出页面渲染 PNG")
    p_page_image.add_argument("task_id")
    p_page_image.add_argument("page_index", type=int, help="从 0 开始的页序号")
    p_page_image.add_argument("-o", "--output-dir", default="output")

    p_download = sub.add_parser("download", help="导出任务识别结果")
    p_download.add_argument("task_id")
    p_download.add_argument("output_format", choices=["markdown", "json"])
    p_download.add_argument("-o", "--output-dir", default="output")

    p_models = sub.add_parser("models", help="模型清单")
    models_sub = p_models.add_subparsers(dest="action", required=True)
    models_sub.add_parser("list", help="列出模型与就绪状态")
    p_model_show = models_sub.add_parser("show", help="查看单个模型")
    p_model_show.add_argument("model_id")

    p_model = sub.add_parser("model", help="模型运维")
    model_sub = p_model.add_subparsers(dest="action", required=True)
    model_sub.add_parser("status", help="检查所有模型的就绪状态")
    p_model_load = model_sub.add_parser("load", help="前置校验并加载模型（不跨命令保持）")
    p_model_load.add_argument("model_id")

    p_engines = sub.add_parser("engines", help="引擎盘查")
    engines_sub = p_engines.add_subparsers(dest="action", required=True)
    engines_sub.add_parser("list", help="列出引擎适配器与外部依赖边界")

    p_batch = sub.add_parser("batch", help="批量运维")
    batch_sub = p_batch.add_subparsers(dest="action", required=True)
    p_run = batch_sub.add_parser("run", help="批量处理文件或目录，并按清单断点续跑")
    p_run.add_argument("inputs", nargs="+", help="PNG / JPEG / PDF 文件或目录（目录只扫一层）")
    p_run.add_argument("--manifest", required=True, help="持久批量清单 JSON 路径")
    p_run.add_argument("--model", default=None, help="模型 id：complex / light（默认清单 default_model）")
    p_run.add_argument("--language", default="", help="语言提示（≤64 字符）")
    p_run.add_argument("--dpi", type=int, default=None, help="PDF 渲染 DPI（72-300）")
    p_run.add_argument("--no-segment", action="store_true", help="关闭长页纵向分段")
    p_run.add_argument("--timeout", type=float, default=1800.0, help="每个文档的最长等待秒数")
    p_run.add_argument("-o", "--output-dir", default="output", help="产物落盘目录（默认 output/）")
    p_resume = batch_sub.add_parser("resume", help="重试可恢复的失败任务")
    p_resume.add_argument("--limit", type=int, default=10)

    p_serve = sub.add_parser("serve", help="启动常驻 FastAPI 服务（CLI 兜底入口）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--no-port-file", action="store_true", help="不写端口文件")

    p_system = sub.add_parser("system", help="系统状态")
    system_sub = p_system.add_subparsers(dest="action", required=True)
    system_sub.add_parser("health", help="探测服务健康端点")
    system_sub.add_parser("gpu", help="GPU 与推理依赖摘要")
    system_sub.add_parser("config", help="递归脱敏后的配置摘要")

    return parser


def _remote_result(
    global_args: dict[str, Any],
    label: str,
    call,
) -> Result | None:
    """远端优先；发现失败或契约不符返回 None，由调用方回落直调。"""
    if global_args.get("--no-remote"):
        return None
    from docscan_swift.cli_remote import RemoteUnavailable
    from docscan_swift.cli_service import discover_server_url

    base = discover_server_url(explicit=global_args.get("--server"))
    if base is None:
        return None
    try:
        return Result.success_result(call(base), command=label)
    except RemoteUnavailable as exc:
        logging.getLogger().warning("远端调用失败，回落直调：%s", exc)
        return None


def _dispatch(args: argparse.Namespace, global_args: dict[str, Any], as_json: bool) -> Result:
    """按阶段逐步接入：P0 首批命令走 service layer。"""
    command = args.command
    action = getattr(args, "action", None) or ""
    label = f"{command} {action}".strip()

    if command == "inspect":
        from docscan_swift.cli_remote import inspect as remote_inspect
        from docscan_swift.cli_service import inspect_file, require_path

        remote = _remote_result(
            global_args, label, lambda base: remote_inspect(base, require_path(args.file, "输入文件"))
        )
        if remote is not None:
            return remote
        return Result.success_result(inspect_file(args.file), command=label)

    if command == "models" and action == "list":
        from docscan_swift.cli_service import models_list

        return Result.success_result(models_list(), command=label)

    if command == "system" and action == "config":
        from docscan_swift.cli_service import system_config

        return Result.success_result(system_config(), command=label)

    if command == "system" and action == "health":
        from docscan_swift.cli_service import system_health

        return Result.success_result(
            system_health(explicit=global_args.get("--server"), no_remote=bool(global_args.get("--no-remote"))),
            command=label,
        )

    if command == "system" and action == "gpu":
        from docscan_swift.cli_service import system_gpu

        return Result.success_result(system_gpu(), command=label)

    if command == "serve":
        from docscan_swift.cli_service import serve

        return Result.success_result(
            serve(
                host=args.host,
                port=args.port,
                write_port_file=not args.no_port_file,
            ),
            command=label,
        )

    if command == "tasks" and action == "_worker":
        from docscan_swift.cli_service import worker_from_request

        return Result.success_result(worker_from_request(args.request), command=label)

    if command == "tasks" and action == "submit":
        from docscan_swift.cli_service import submit_task_async, submit_task_sync

        params = {
            "file": args.file,
            "model": args.model,
            "language": args.language,
            "dpi": args.dpi,
            "no_segment": args.no_segment,
            "wait": args.wait,
            "timeout": args.timeout,
            "output_dir": args.output_dir,
            "allow_fallback": args.allow_fallback,
        }
        from docscan_swift.cli_service import remote_submit

        remote = _remote_result(global_args, label, lambda base: remote_submit(base, params))
        if remote is not None:
            return remote
        data = submit_task_sync(params) if args.wait else submit_task_async(params)
        return Result.success_result(data, command=label)

    if command == "tasks" and action == "get":
        from docscan_swift.cli_remote import tasks_get
        from docscan_swift.cli_service import load_task_view

        remote = _remote_result(global_args, label, lambda base: tasks_get(base, args.task_id))
        if remote is not None:
            return remote
        return Result.success_result(load_task_view(args.task_id), command=label)

    if command == "tasks" and action == "list":
        from docscan_swift.cli_remote import tasks_list as remote_list
        from docscan_swift.cli_service import tasks_list

        remote = _remote_result(global_args, label, lambda base: remote_list(base))
        if remote is not None:
            return remote
        return Result.success_result(tasks_list(args.limit), command=label)

    if command == "tasks" and action == "cancel":
        from docscan_swift.cli_remote import tasks_cancel
        from docscan_swift.cli_service import tasks_cancel as local_cancel

        remote = _remote_result(global_args, label, lambda base: tasks_cancel(base, args.task_id))
        if remote is not None:
            return remote
        return Result.success_result(local_cancel(args.task_id), command=label)

    if command == "tasks" and action == "retry":
        from docscan_swift.cli_remote import tasks_retry
        from docscan_swift.cli_service import tasks_retry as local_retry

        remote = _remote_result(global_args, label, lambda base: tasks_retry(base, args.task_id))
        if remote is not None:
            return remote
        return Result.success_result(local_retry(args.task_id), command=label)

    if command == "pages" and action == "image":
        from docscan_swift.cli_remote import page_image
        from docscan_swift.cli_service import export_artifact, save_remote_artifact

        def _remote_page(base: str):
            content, _content_type = page_image(base, args.task_id, args.page_index)
            return save_remote_artifact(
                args.task_id, "page", content, args.output_dir, page_index=args.page_index
            )

        remote = _remote_result(global_args, label, _remote_page)
        if remote is not None:
            return remote
        return Result.success_result(
            export_artifact(
                args.task_id, "page", page_index=args.page_index, output_dir=args.output_dir
            ),
            command=label,
        )

    if command == "download":
        from docscan_swift.cli_remote import download as remote_download
        from docscan_swift.cli_service import export_artifact, save_remote_artifact

        def _remote_download(base: str):
            content, _content_type = remote_download(base, args.task_id, args.output_format)
            return save_remote_artifact(
                args.task_id, args.output_format, content, args.output_dir
            )

        remote = _remote_result(global_args, label, _remote_download)
        if remote is not None:
            return remote
        return Result.success_result(
            export_artifact(args.task_id, args.output_format, output_dir=args.output_dir),
            command=label,
        )

    if command == "models" and action == "show":
        from docscan_swift.cli_service import models_show

        return Result.success_result(models_show(args.model_id), command=label)

    if command == "model" and action == "status":
        from docscan_swift.cli_service import model_status

        return Result.success_result(model_status(), command=label)

    if command == "model" and action == "load":
        from docscan_swift.cli_service import model_load

        return Result.success_result(model_load(args.model_id), command=label)

    if command == "engines" and action == "list":
        from docscan_swift.cli_service import engines_list

        return Result.success_result(engines_list(), command=label)

    if command == "batch" and action == "run":
        from docscan_swift.batch import run_batch
        from docscan_swift.models import load_manifest

        if args.dpi is not None and not 72 <= args.dpi <= 300:
            raise ValueError("--dpi 必须在 72 到 300 之间")
        if len(args.language.strip()) > 64:
            raise ValueError("--language 最多 64 个字符")
        summary = run_batch(
            args.inputs,
            manifest_path=args.manifest,
            output_dir=args.output_dir,
            model=args.model or load_manifest()["default_model"],
            language_hint=args.language,
            render_dpi=args.dpi,
            segment_long_pages=not args.no_segment,
            timeout=args.timeout,
        )
        if summary["status"] == "SUCCEEDED":
            return Result.success_result(summary, command=label)
        code = "MODEL_NOT_READY" if summary["status"] == "NOT_READY" else "BATCH_FAILED"
        return Result.failure(
            f"批量处理未全部完成：{summary['status']}",
            code,
            command=label,
            details=summary,
        )

    if command == "batch" and action == "resume":
        from docscan_swift.cli_service import batch_resume, remote_batch_resume

        remote = _remote_result(
            global_args, label, lambda base: remote_batch_resume(base, args.limit)
        )
        if remote is not None:
            return remote
        return Result.success_result(batch_resume(args.limit), command=label)

    return Result.failure(
        f"{label} 尚未实现（P0-P4 已交付 inspect / tasks / pages / download / models / engines / model / batch / serve / system）",
        "RUNTIME_ERROR",
        command=label,
    )


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        rest, global_args = _extract_global_args(raw)
    except ValueError as exc:
        return emit(Result.failure(str(exc), "USAGE_ERROR", command="docscan"), "--json" in raw)
    as_json = bool(global_args.get("--json"))
    if as_json:
        begin_json_mode()
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG if global_args.get("--verbose") else logging.WARNING)
    if not any(isinstance(handler, logging.StreamHandler) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    try:
        parser = build_parser()
        try:
            args = parser.parse_args(rest)
        except SystemExit as exc:
            return EXIT_USAGE_ERROR if exc.code else 0
        try:
            if global_args.get("--data-dir"):
                os.environ["DOCSCAN_DATA_DIR"] = global_args["--data-dir"]
            result = _dispatch(args, global_args, as_json)
        except ValueError as exc:
            result = Result.failure(str(exc), "USAGE_ERROR", command=args.command)
        except FileNotFoundError as exc:
            result = Result.failure(str(exc), "USAGE_ERROR", command=args.command)
        except KeyError as exc:
            result = Result.failure(
                f"未知对象 {exc}；请用 --help 查看可选值", "USAGE_ERROR", command=args.command
            )
        except Exception as exc:  # noqa: BLE001 - CLI 顶层统一收口，DocScanError 单独映射
            from docscan_swift.errors import DocScanError

            if isinstance(exc, DocScanError):
                result = Result.failure(
                    exc.message,
                    exc.code,
                    command=args.command,
                    details=exc.details,
                )
            else:
                result = Result.failure(
                    f"{type(exc).__name__}: {exc}", "RUNTIME_ERROR", command=args.command
                )
        return emit(result, as_json)
    finally:
        if as_json:
            end_json_mode()


if __name__ == "__main__":
    sys.exit(main())
