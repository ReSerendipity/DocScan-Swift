from __future__ import annotations

import importlib.util
import json
import logging
import tempfile
import threading
from pathlib import Path
from typing import Any

from docscan_swift.adapters.base import Block, ModelStatus, OCRAdapter, OCRResult
from docscan_swift.config import Settings
from docscan_swift.errors import AdapterError, ModelNotReadyError


def _has_model_files(path: Path | None) -> bool:
    if path is None or not path.is_dir():
        return False
    patterns = (
        "*.safetensors",
        "*.pdparams",
        "*.pdmodel",
        "model_config.json",
        "config.json",
    )
    return any(any(path.glob(pattern)) for pattern in patterns)


def _model_name_from_dir(path: Path | None, fallback: str) -> str:
    """Read the official model name from a local Paddle model directory.

    PaddleX validates that the configured name matches the directory's own
    metadata. The official pipeline defaults to PP-DocLayoutV3 for v1.6, so a
    user-provided PP-DocLayoutV2 directory must keep its real name.
    """
    if path is None:
        return fallback
    config_path = path / "config.json"
    if config_path.is_file():
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            global_section = payload.get("Global")
            if isinstance(global_section, dict) and isinstance(global_section.get("model_name"), str):
                return global_section["model_name"]
            if isinstance(payload.get("model_name"), str):
                return payload["model_name"]
    inference_yml = path / "inference.yml"
    if inference_yml.is_file():
        try:
            for line in inference_yml.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("model_name:"):
                    value = stripped.split(":", 1)[1].strip().strip("'\"")
                    if value:
                        return value
        except OSError:
            pass
    return fallback


class PaddleAdapter(OCRAdapter):
    model_id = "PaddleOCR-VL-1.6-0.9B"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._pipeline: Any = None
        self._pipeline_lock = threading.Lock()

    def status(self) -> ModelStatus:
        if not _has_model_files(self.settings.paddle_layout_dir):
            return ModelStatus(
                "NOT_READY",
                "Set DOCSCAN_PADDLE_LAYOUT_DIR to a local PP-DocLayoutV2 model directory.",
                self.model_id,
            )
        if not _has_model_files(self.settings.paddle_vlm_dir):
            return ModelStatus(
                "NOT_READY",
                "Set DOCSCAN_PADDLE_VLM_DIR to a local PaddleOCR-VL-1.6 model directory.",
                self.model_id,
            )
        try:
            installed = importlib.util.find_spec("paddleocr") is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            installed = False
        if not installed:
            return ModelStatus(
                "NOT_READY",
                "Install the official paddleocr[doc-parser] dependency in the model environment.",
                self.model_id,
            )
        return ModelStatus(
            "READY",
            "Local PaddleOCR-VL-1.6 and PP-DocLayoutV2 directories are configured.",
            self.model_id,
        )

    def _get_pipeline(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        with self._pipeline_lock:
            if self._pipeline is not None:
                return self._pipeline
            readiness = self.status()
            if readiness.status != "READY":
                raise ModelNotReadyError(readiness.detail)
            logging.getLogger("docscan.model").info(
                "模型首次加载：PaddleOCR-VL（版面=%s，VLM=%s，设备=%s）",
                self.settings.paddle_layout_dir,
                self.settings.paddle_vlm_dir,
                self.settings.paddle_device,
            )
            try:
                from paddleocr import PaddleOCRVL

                self._pipeline = PaddleOCRVL(
                    pipeline_version="v1.6",
                    layout_detection_model_name=_model_name_from_dir(
                        self.settings.paddle_layout_dir, "PP-DocLayoutV2"
                    ),
                    layout_detection_model_dir=str(self.settings.paddle_layout_dir),
                    vl_rec_model_name=_model_name_from_dir(
                        self.settings.paddle_vlm_dir, "PaddleOCR-VL-1.6-0.9B"
                    ),
                    vl_rec_model_dir=str(self.settings.paddle_vlm_dir),
                    device=self.settings.paddle_device,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_layout_detection=True,
                )
            except ModelNotReadyError:
                raise
            except Exception as exc:
                raise AdapterError(
                    f"PaddleOCR-VL could not initialize: {type(exc).__name__}: {exc}"
                ) from exc
        return self._pipeline

    @staticmethod
    def _content_text(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            for key in ("html", "markdown", "text", "content"):
                if isinstance(value.get(key), str):
                    return value[key]
        return json.dumps(value, ensure_ascii=False) if value is not None else ""

    def _read_result(self, result: Any) -> OCRResult:
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="paddle-result-", dir=self.settings.data_dir) as temp:
            output_dir = Path(temp)
            try:
                result.save_to_json(save_path=output_dir)
                result.save_to_markdown(save_path=output_dir)
            except Exception as exc:
                raise AdapterError("PaddleOCR-VL could not export its official result files.") from exc
            json_files = sorted(output_dir.rglob("*.json"))
            markdown_files = sorted(output_dir.rglob("*.md"))
            if not json_files:
                raise AdapterError("PaddleOCR-VL did not produce a JSON result file.")
            try:
                payload = json.loads(json_files[0].read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise AdapterError("PaddleOCR-VL produced an unreadable JSON result file.") from exc
            markdown = ""
            if markdown_files:
                markdown = markdown_files[0].read_text(encoding="utf-8")
            else:
                fallback = getattr(result, "markdown", "")
                if isinstance(fallback, str):
                    markdown = fallback
                elif isinstance(fallback, dict):
                    markdown = self._content_text(fallback)
            parsing = payload.get("parsing_res_list", [])
            if not isinstance(parsing, list):
                raise AdapterError("PaddleOCR-VL returned an invalid parsing_res_list.")
            blocks: list[Block] = []
            for index, item in enumerate(parsing):
                if not isinstance(item, dict):
                    continue
                bbox = item.get("block_bbox")
                if not isinstance(bbox, list) or len(bbox) != 4:
                    bbox = None
                else:
                    try:
                        bbox = [float(value) for value in bbox]
                    except (TypeError, ValueError):
                        bbox = None
                order_value = item.get("block_order", index)
                try:
                    order = int(order_value)
                except (TypeError, ValueError):
                    order = index
                blocks.append(
                    Block(
                        label=str(item.get("block_label") or "text"),
                        content=self._content_text(item.get("block_content")),
                        bbox=bbox,
                        order=order,
                        block_id=str(item["block_id"]) if item.get("block_id") is not None else None,
                    )
                )
            return OCRResult(markdown=markdown, blocks=blocks, coordinate_space="pixel", raw=payload)

    def recognize(self, image_path: Path, options: dict[str, Any]) -> OCRResult:
        pipeline = self._get_pipeline()
        try:
            output = pipeline.predict(str(image_path))
            results = list(output)
        except (AdapterError, ModelNotReadyError):
            raise
        except Exception as exc:
            raise AdapterError(
                f"PaddleOCR-VL inference failed: {type(exc).__name__}: {exc}"
            ) from exc
        if not results:
            return OCRResult(coordinate_space="pixel")
        parsed = [self._read_result(result) for result in results]
        return OCRResult(
            markdown="\n\n".join(result.markdown for result in parsed if result.markdown),
            blocks=[block for result in parsed for block in result.blocks],
            coordinate_space="pixel",
            raw=[result.raw for result in parsed],
        )
