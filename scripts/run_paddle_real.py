"""Round-2 real PaddleOCR-VL-1.6 inference with GPU/time telemetry.

Runs the official ``PaddleOCRVL`` pipeline (PP-DocLayoutV2 layout detection +
PaddleOCR-VL-1.6 VLM recognition) on a single image, exports the official
Markdown/JSON files, and writes ``metrics.json`` plus ``run.log``. Every number
in the metrics file is measured in this process; there is no mock path.
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("docscan.paddle.real")


def _setup_logging(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("docscan.paddle.real")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(output_dir / "run.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(stream)
    logger.addHandler(file_handler)


def _nvidia_smi() -> tuple[int, int] | None:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=15,
        ).strip()
        used, total = [int(value.strip()) for value in out.splitlines()[0].split(",")]
        return used, total
    except Exception:
        return None


class GpuSampler(threading.Thread):
    def __init__(self, interval: float = 0.5) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self._stop_event = threading.Event()
        self.samples: list[dict[str, Any]] = []

    def run(self) -> None:
        while not self._stop_event.is_set():
            reading = _nvidia_smi()
            if reading is not None:
                self.samples.append({"t": time.time(), "used_mib": reading[0], "total_mib": reading[1]})
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5)

    @property
    def peak_used_mib(self) -> int:
        return max((sample["used_mib"] for sample in self.samples), default=0)


def _collect_param_dtypes(pipeline: Any) -> dict[str, list[str]]:
    """Report the real parameter dtypes of the layout and VLM sub-models."""
    try:
        import paddle
    except Exception:  # pragma: no cover - paddle is required for real runs
        return {}

    def dtypes_of(candidate: Any) -> list[str]:
        if isinstance(candidate, paddle.nn.Layer):
            try:
                return sorted({str(param.dtype) for param in candidate.parameters()})
            except Exception:
                return []
        inner = getattr(candidate, "model", None)
        if isinstance(inner, paddle.nn.Layer):
            try:
                return sorted({str(param.dtype) for param in inner.parameters()})
            except Exception:
                return []
        return []

    result: dict[str, list[str]] = {}
    root = getattr(pipeline, "paddlex_pipeline", None)
    inner_pipeline = getattr(root, "_pipeline", None)
    for name in ("layout_det_model", "vl_rec_model"):
        candidate = getattr(inner_pipeline, name, None)
        if candidate is None:
            continue
        dtypes = dtypes_of(candidate)
        if not dtypes:
            declared = getattr(candidate, "dtype", None)
            if isinstance(declared, str) and declared:
                dtypes = [declared]
        if not dtypes:
            runner = getattr(candidate, "runner", None)
            for key in ("precision", "dtype"):
                value = getattr(runner, key, None)
                if isinstance(value, str) and value:
                    dtypes = [value]
                    break
        if dtypes:
            result[name] = dtypes
    return result


def _export(result: Any, official_dir: Path) -> tuple[Path | None, Path | None]:
    official_dir.mkdir(parents=True, exist_ok=True)
    json_path = markdown_path = None
    try:
        result.save_to_json(save_path=str(official_dir))
    except Exception as exc:  # surface, do not hide
        LOGGER.error("save_to_json failed: %s: %s", type(exc).__name__, exc)
    try:
        result.save_to_markdown(save_path=str(official_dir))
    except Exception as exc:
        LOGGER.error("save_to_markdown failed: %s: %s", type(exc).__name__, exc)
    json_files = sorted(official_dir.rglob("*.json"))
    markdown_files = sorted(official_dir.rglob("*.md"))
    json_path = json_files[0] if json_files else None
    markdown_path = markdown_files[0] if markdown_files else None
    return json_path, markdown_path


def _summarize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    parsing = payload.get("parsing_res_list") or []
    labels: dict[str, int] = {}
    for item in parsing:
        if isinstance(item, dict):
            label = str(item.get("block_label") or "unknown")
            labels[label] = labels.get(label, 0) + 1
    return {
        "keys": sorted(payload.keys()),
        "block_count": len(parsing),
        "block_labels": labels,
        "table_count": labels.get("table", 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--layout-dir", required=True)
    parser.add_argument("--vlm-dir", required=True)
    parser.add_argument("--device", default="gpu")
    parser.add_argument("--pipeline-version", default="v1.6")
    parser.add_argument("--layout-model-name", default="PP-DocLayoutV2")
    parser.add_argument("--vlm-model-name", default="PaddleOCR-VL-1.6-0.9B")
    args = parser.parse_args()

    image_path = Path(args.image).resolve()
    output_dir = Path(args.output_dir).resolve()
    _setup_logging(output_dir)
    official_dir = output_dir / "official"

    LOGGER.info("image=%s bytes=%d", image_path, image_path.stat().st_size)
    LOGGER.info("layout_dir=%s", args.layout_dir)
    LOGGER.info("vlm_dir=%s", args.vlm_dir)

    baseline = _nvidia_smi()
    LOGGER.info("gpu baseline used/total = %s", baseline)
    sampler = GpuSampler()
    sampler.start()

    metrics: dict[str, Any] = {
        "project": "DocScan-Swift",
        "round": "R2",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version.split()[0],
        "pipeline_version": args.pipeline_version,
        "device_arg": args.device,
        "input": {"path": str(image_path), "bytes": image_path.stat().st_size},
        "gpu_baseline_mib": baseline[0] if baseline else None,
        "gpu_total_mib": baseline[1] if baseline else None,
        "batch": 1,
        "exit_code": 1,
    }

    exit_code = 1
    try:
        t_import = time.perf_counter()
        import paddle
        from paddleocr import PaddleOCRVL

        metrics["paddle_version"] = paddle.__version__
        metrics["cuda_compiled"] = paddle.is_compiled_with_cuda()
        metrics["paddle_device"] = paddle.device.get_device()
        import paddleocr

        metrics["paddleocr_version"] = paddleocr.__version__
        import paddlex

        metrics["paddlex_version"] = paddlex.__version__
        metrics["import_seconds"] = round(time.perf_counter() - t_import, 3)
        LOGGER.info(
            "versions paddle=%s paddleocr=%s paddlex=%s cuda=%s device=%s",
            metrics["paddle_version"],
            metrics["paddleocr_version"],
            metrics["paddlex_version"],
            metrics["cuda_compiled"],
            metrics["paddle_device"],
        )

        t_load = time.perf_counter()
        pipeline = PaddleOCRVL(
            pipeline_version=args.pipeline_version,
            layout_detection_model_name=args.layout_model_name,
            layout_detection_model_dir=str(Path(args.layout_dir).resolve()),
            vl_rec_model_name=args.vlm_model_name,
            vl_rec_model_dir=str(Path(args.vlm_dir).resolve()),
            device=args.device,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_layout_detection=True,
        )
        metrics["load_seconds"] = round(time.perf_counter() - t_load, 3)
        LOGGER.info("pipeline loaded in %.3f s", metrics["load_seconds"])
        metrics["param_dtypes"] = _collect_param_dtypes(pipeline)

        t_infer = time.perf_counter()
        results = list(pipeline.predict(str(image_path)))
        metrics["infer_seconds"] = round(time.perf_counter() - t_infer, 3)
        LOGGER.info("predict returned %d result(s) in %.3f s", len(results), metrics["infer_seconds"])
        if not results:
            raise RuntimeError("PaddleOCRVL.predict returned no results")

        result = results[0]
        json_path, markdown_path = _export(result, official_dir)
        metrics["official_json"] = str(json_path) if json_path else None
        metrics["official_markdown"] = str(markdown_path) if markdown_path else None

        payload = None
        if json_path is not None:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            metrics["payload"] = _summarize_payload(payload)

        markdown = markdown_path.read_text(encoding="utf-8") if markdown_path else ""
        if not markdown:
            fallback = getattr(result, "markdown", "")
            markdown = fallback if isinstance(fallback, str) else json.dumps(fallback, ensure_ascii=False)
        (output_dir / "output.md").write_text(markdown, encoding="utf-8")
        if payload is not None:
            (output_dir / "output.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        metrics["markdown_chars"] = len(markdown)

        checks = {
            "chinese_keyword_title": "智能运维" in markdown,
            "chinese_keyword_metric": "设备健康度" in markdown,
            "english_keyword": "Intelligent" in markdown or "Maintenance" in markdown,
            "table_number": "91.2" in markdown,
            "nonempty_markdown": len(markdown.strip()) > 0,
        }
        metrics["content_checks"] = checks
        LOGGER.info("content checks: %s", checks)
        if not all(checks.values()):
            LOGGER.warning("not all content checks passed; inspect output.md before claiming success")

        exit_code = 0
    except Exception as exc:
        LOGGER.exception("real inference failed: %s: %s", type(exc).__name__, exc)
        metrics["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        time.sleep(0.5)
        sampler.stop()
        metrics["peak_vram_mib"] = sampler.peak_used_mib
        metrics["gpu_samples"] = len(sampler.samples)
        metrics["exit_code"] = exit_code
        (output_dir / "metrics.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        LOGGER.info("exit_code=%d peak_vram=%d MiB", exit_code, metrics["peak_vram_mib"])
    return exit_code


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
