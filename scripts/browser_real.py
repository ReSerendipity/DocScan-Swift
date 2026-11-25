"""DocScan-Swift 浏览器真实链路验收脚本。

阶段 A（--prepare-only）只验证 NOT_READY 页面语义、文件选择与页数预览，不触发 OCR；
输入支持 PNG / JPEG / PDF（PDF 必须提供 --expected-pages）。
真实阶段通过页面控件上传、识别、下载 Markdown 并校验内容。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

PROJECT = "DocScan-Swift"
DEFAULT_PORT = 8874
VIEWPORT = {"width": 1440, "height": 1000}
MODEL_ID = "complex"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="DocScan-Swift 浏览器验收（--prepare-only 只验证 NOT_READY 语义）"
    )
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{DEFAULT_PORT}")
    parser.add_argument("--input", default="results/real-20261125-110004/input.png")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--timeout", type=float, default=900.0, help="秒；默认 900")
    parser.add_argument(
        "--expected-pages",
        type=int,
        default=None,
        help="断言预览与任务页数；PDF 输入必填",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="只验证页面状态、文件输入与按钮禁用语义，禁止触发真实任务",
    )
    return parser.parse_args(argv)


def detect_input_kind(path: Path) -> str:
    header = path.read_bytes()[:1024]
    if header.startswith(b"%PDF-"):
        return "pdf"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return "unknown"


def write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def validate_screenshot(path: Path, viewport: dict) -> dict:
    from PIL import Image, ImageStat

    image = Image.open(path).convert("RGB")
    stat = ImageStat.Stat(image)
    stddev = sum(stat.stddev) / 3.0
    ok = image.size == (viewport["width"], viewport["height"]) and stddev > 3.0
    return {"file": path.name, "size": list(image.size), "stddev": round(stddev, 2), "ok": ok}


TABLE_HEADERS = ("指标", "季度计划", "季度实际", "偏差")
TABLE_VALUES = ("91.2", "2.1", "-6.8%", "1.2")
TABLE_SHAPE = (5, 4)


def _html_tables(text: str) -> list[list[list[str]]]:
    tables = []
    for table_html in re.findall(r"<table\b[^>]*>(.*?)</table>", text, re.I | re.S):
        rows = []
        for row_html in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table_html, re.I | re.S):
            cells = [re.sub(r"<[^>]+>", "", cell).replace("&nbsp;", " ").strip()
                     for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row_html, re.I | re.S)]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _pipe_table(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def _validate_table(text: str) -> dict:
    tables = _html_tables(text)
    pipe_rows = _pipe_table(text)
    if tables:
        rows = max(tables, key=len)
    elif pipe_rows:
        rows = pipe_rows
    else:
        rows = []
    cells = [cell for row in rows for cell in row]
    joined = " ".join(cells)
    shape_ok = len(rows) == TABLE_SHAPE[0] and all(len(row) == TABLE_SHAPE[1] for row in rows)
    headers_ok = all(header in joined for header in TABLE_HEADERS)
    values_ok = all(value in joined for value in TABLE_VALUES)
    return {"rows": len(rows), "cols": len(rows[0]) if rows else 0,
            "cells": len(cells), "shape_5x4": shape_ok,
            "key_headers": headers_ok, "key_values": values_ok}


def validate_markdown(text: str) -> dict:
    chinese = re.search(r"[\u4e00-\u9fff]", text) is not None
    english = re.search(r"[A-Za-z]{2,}", text) is not None
    table = _validate_table(text)
    unparsed = "unparsed" in text
    ok = (bool(text.strip()) and chinese and english and table["shape_5x4"]
          and table["key_headers"] and table["key_values"] and not unparsed)
    return {"bytes_text": len(text.encode("utf-8")), "chinese": chinese, "english": english,
            "table": table, "contains_unparsed": unparsed, "ok": ok}


def validate_pdf_markdown(text: str, page_count: int) -> dict:
    found = sorted({int(number) for number in re.findall(r"<!-- Page (\d+) -->", text)})
    expected = list(range(1, page_count + 1))
    annotations = found == expected
    unparsed = "unparsed" in text
    ok = bool(text.strip()) and annotations and not unparsed
    return {"bytes_text": len(text.encode("utf-8")), "page_annotations": annotations,
            "pages_found": found, "pages_expected": expected,
            "contains_unparsed": unparsed, "ok": ok}


def main(argv=None) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    parsed_base = urlparse(base)
    port = parsed_base.port

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.is_file():
        print(f"[blocked] 样本不存在：{input_path}", file=sys.stderr)
        return 2
    kind = detect_input_kind(input_path)
    if kind == "unknown":
        print(f"[blocked] 仅支持 PNG / JPEG / PDF 样本：{input_path}", file=sys.stderr)
        return 2
    if args.expected_pages is not None and args.expected_pages < 1:
        print("[blocked] --expected-pages 必须是正整数", file=sys.stderr)
        return 2
    if kind == "pdf" and args.expected_pages is None:
        print("[blocked] PDF 输入必须提供 --expected-pages", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    prefix = "browser-prep" if args.prepare_only else "browser-real"
    out_dir = Path(args.output_dir) if args.output_dir else Path("results") / f"{prefix}-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print(f"[blocked] Playwright 不可用：{exc}", file=sys.stderr)
        return 2

    started = now_iso()
    t0 = time.time()
    checks = {
        "status_ready": False,
        "status_not_ready": False,
        "model_list_loaded": False,
        "complex_notready_visible": False,
        "complex_ready_visible": False,
        "file_upload_preview": False,
        "page_count_preview": False,
        "start_disabled_in_not_ready": False,
        "no_job_created": False,
        "no_third_party_requests": False,
        "screenshots_valid": False,
        "real_job_started": False,
        "terminal_success": False,
        "page_count_matches": False,
        "result_visible": False,
        "download_nonempty": False,
        "markdown_page_annotations": False,
        "artifact_valid": False,
        "no_demo": False,
    }
    console_lines: list[str] = []
    page_errors: list[str] = []
    network: list[dict] = []
    screenshots: list[dict] = []
    artifacts: dict = {}
    status_payload: dict = {}
    error_msg = ""

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge", headless=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 无法启动系统 Edge：{exc}", file=sys.stderr)
            return 2

        ctx = browser.new_context(viewport=VIEWPORT, accept_downloads=True, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: console_lines.append(f"[{m.type}] {m.text}"))
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: network.append(
            {"method": r.request.method, "url": r.url, "status": r.status,
             "resource_type": r.request.resource_type}
        ))

        def same_origin(url: str) -> bool:
            p = urlparse(url)
            if p.scheme not in ("http", "https"):
                return True
            return (p.hostname in ("127.0.0.1", "localhost", "::1")) and p.port == port

        def shot(name: str) -> None:
            path = out_dir / name
            page.screenshot(path=str(path), full_page=False)
            screenshots.append(validate_screenshot(path, VIEWPORT))

        try:
            resp = ctx.request.get(f"{base}/api/models", timeout=30_000)
            status_payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 状态端点不可用：{exc}", file=sys.stderr)
            browser.close()
            return 2

        complex_model = next(
            (m for m in status_payload.get("models", []) if m.get("id") == MODEL_ID), {}
        )
        ready = complex_model.get("readiness_status") == "READY"
        checks["status_ready"] = ready
        checks["status_not_ready"] = not ready

        if args.prepare_only and ready:
            error_msg = "准备阶段要求 NOT_READY 开发模式，但 /api/models 的 complex 档为 READY"
        if not args.prepare_only and not ready:
            print("[blocked] 真实阶段要求 complex 档 READY，当前非 READY", file=sys.stderr)
            browser.close()
            return 2

        page.goto(base + "/", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_function(
            "document.querySelectorAll('#modelStatuses .model-status').length >= 2",
            timeout=30_000,
        )
        page.select_option("#modelSelect", MODEL_ID)
        layout = page.evaluate(
            "(() => { const m = document.querySelector('main'); const r = m ? m.getBoundingClientRect() : null;"
            " return { title: document.title, scrollWidth: document.documentElement.scrollWidth,"
            " innerWidth: window.innerWidth, mainWidth: r ? r.width : 0, mainHeight: r ? r.height : 0,"
            " mainRight: r ? r.right : 0 }; })()"
        )
        model_text = page.locator("#modelStatuses").inner_text()
        option_texts = page.locator("#modelSelect option").all_inner_texts()
        body_text = page.locator("body").inner_text()
        checks["model_list_loaded"] = len(option_texts) >= 2 and any(
            "PaddleOCR-VL-1.6" in text for text in option_texts
        )
        checks["complex_notready_visible"] = "NOT_READY · PaddlePaddle" in model_text
        checks["complex_ready_visible"] = bool(re.search(r"(?<!NOT_)READY · PaddlePaddle", model_text))
        checks["no_demo"] = "DEMO" not in body_text

        no_overflow = layout["scrollWidth"] <= layout["innerWidth"] + 1
        main_ok = layout["mainWidth"] > 0 and layout["mainHeight"] > 0 and layout["mainRight"] <= layout["innerWidth"] + 1

        if args.prepare_only:
            shot("01-notready.png")
        else:
            shot("01-ready.png")

        page.set_input_files("#fileInput", str(input_path))
        page.wait_for_function(
            f"document.getElementById('fileInfo').textContent.indexOf('{input_path.name}') !== -1",
            timeout=30_000,
        )
        file_info = page.locator("#fileInfo").inner_text()
        checks["file_upload_preview"] = input_path.name in file_info
        if args.expected_pages is not None:
            page.wait_for_function(
                f"document.getElementById('fileInfo').textContent.indexOf('{args.expected_pages} 页') !== -1",
                timeout=30_000,
            )
            file_info = page.locator("#fileInfo").inner_text()
            checks["page_count_preview"] = f"{args.expected_pages} 页" in file_info

        if args.prepare_only:
            checks["start_disabled_in_not_ready"] = page.locator("#startButton").is_disabled()
            shot("02-preview-notready.png")
            posts = [n for n in network if n["method"] == "POST" and "/api/tasks" in n["url"]]
            task_view_visible = page.evaluate(
                "!document.getElementById('taskView').hidden"
            )
            checks["no_job_created"] = not posts and not task_view_visible
        else:
            page.select_option("#modelSelect", MODEL_ID)
            page.click("#startButton")
            checks["real_job_started"] = True
            page.wait_for_selector("#taskView", state="visible", timeout=30_000)
            shot("02-progress.png")
            page.wait_for_function(
                "document.getElementById('statusBadge').textContent === 'SUCCEEDED'",
                timeout=int(args.timeout * 1000),
            )
            checks["terminal_success"] = True
            if args.expected_pages is not None:
                page.wait_for_function(
                    f"document.getElementById('pageCount').textContent === '{args.expected_pages}'",
                    timeout=60_000,
                )
                checks["page_count_matches"] = True
            page.wait_for_function(
                "document.getElementById('downloadMarkdown').hidden === false",
                timeout=60_000,
            )
            page.locator("#markdownTab").click()
            output_text = page.locator("#outputText").inner_text()
            checks["result_visible"] = bool(output_text.strip()) and "尚未生成识别文本" not in output_text
            shot("03-done.png")
            with page.expect_download(timeout=60_000) as download_info:
                page.click("#downloadMarkdown")
            download = download_info.value
            target = out_dir / (download.suggested_filename or "result.md")
            download.save_as(str(target))
            size = target.stat().st_size
            checks["download_nonempty"] = size > 0
            text = target.read_text(encoding="utf-8", errors="replace")
            if kind == "pdf":
                md = validate_pdf_markdown(text, args.expected_pages)
                checks["markdown_page_annotations"] = md["page_annotations"]
            else:
                md = validate_markdown(text)
            artifacts = {"file": target.name, "bytes": size, "sha256": sha256_file(target),
                         "markdown": md}
            checks["artifact_valid"] = md["ok"]
            if not md["ok"]:
                error_msg = error_msg or f"Markdown 校验失败：{md}"

        third_party = [n for n in network if not same_origin(n["url"])]
        checks["no_third_party_requests"] = not third_party
        checks["screenshots_valid"] = all(s["ok"] for s in screenshots) and bool(screenshots)
        if not no_overflow:
            error_msg = error_msg or "页面存在横向溢出，截图右缘可能被裁切"
        if not main_ok:
            error_msg = error_msg or "页面主体不可见"

        ctx.close()
        browser.close()

    if args.prepare_only:
        required = ["status_not_ready", "model_list_loaded", "complex_notready_visible",
                    "file_upload_preview", "start_disabled_in_not_ready", "no_job_created"]
        if args.expected_pages is not None:
            required.append("page_count_preview")
    else:
        required = ["status_ready", "complex_ready_visible", "no_demo", "file_upload_preview", "real_job_started",
                    "terminal_success", "result_visible", "download_nonempty", "artifact_valid"]
        if args.expected_pages is not None:
            required += ["page_count_preview", "page_count_matches"]
        if kind == "pdf":
            required.append("markdown_page_annotations")
    ok = (error_msg == "" and all(checks[k] for k in required)
          and checks["screenshots_valid"] and checks["no_third_party_requests"])

    finished = now_iso()
    acceptance = {
        "project": PROJECT,
        "base_url": base,
        "started_at": started,
        "finished_at": finished,
        "prepare_only": bool(args.prepare_only),
        "browser": {"channel": "msedge", "headless": True, "viewport": VIEWPORT},
        "input": {"path": str(input_path), "bytes": input_path.stat().st_size,
                  "sha256": sha256_file(input_path), "kind": kind,
                  "expected_pages": args.expected_pages},
        "checks": checks,
        "artifacts": artifacts,
        "screenshots": screenshots,
        "service_log": "见 console.log 与服务端日志",
        "ok": ok,
        "error": error_msg,
    }
    metrics = {
        "project": PROJECT,
        "mode": "prepare-only" if args.prepare_only else "real",
        "base_url": base,
        "port": port,
        "duration_s": round(time.time() - t0, 2),
        "input_kind": kind,
        "expected_pages": args.expected_pages,
        "status_payload": status_payload,
        "layout": layout,
        "requests": len(network),
        "third_party_requests": len(third_party),
        "exit_code": 0 if ok else 1,
    }
    write_json(out_dir / "acceptance.json", acceptance)
    write_json(out_dir / "metrics.json", metrics)
    write_json(out_dir / "network.json", network)
    (out_dir / "console.log").write_text("\n".join(console_lines), encoding="utf-8")
    (out_dir / "pageerror.log").write_text("\n".join(page_errors), encoding="utf-8")

    print(f"[{PROJECT}] {'OK' if ok else 'FAIL'} -> {out_dir}")
    for key, value in checks.items():
        print(f"  {key}: {value}")
    if error_msg:
        print(f"  error: {error_msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
