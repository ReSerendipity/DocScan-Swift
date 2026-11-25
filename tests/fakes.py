from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from docscan_swift.adapters.base import ModelStatus, OCRAdapter, OCRResult


class FakeAdapter(OCRAdapter):
    model_id = "fake-model"

    def __init__(
        self,
        *,
        ready: bool = True,
        detail: str = "Fake model is ready.",
        result: OCRResult | None = None,
        results: list[OCRResult] | None = None,
        error: Exception | None = None,
        on_call: Callable[[], None] | None = None,
    ) -> None:
        self.ready = ready
        self.detail = detail
        self.result = result or OCRResult()
        self.results = results or []
        self.error = error
        self.on_call = on_call
        self.calls = 0

    def status(self) -> ModelStatus:
        return ModelStatus("READY" if self.ready else "NOT_READY", self.detail, self.model_id)

    def recognize(self, image_path: Path, options: dict[str, Any]) -> OCRResult:
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.error is not None:
            raise self.error
        if self.results:
            return self.results[min(self.calls - 1, len(self.results) - 1)]
        return self.result
