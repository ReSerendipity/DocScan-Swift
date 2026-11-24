from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelStatus:
    status: str
    detail: str
    model_id: str | None = None


@dataclass(frozen=True)
class Block:
    label: str
    content: str
    bbox: list[float] | None = None
    order: int | None = None
    block_id: str | None = None


@dataclass(frozen=True)
class OCRResult:
    markdown: str = ""
    blocks: list[Block] = field(default_factory=list)
    coordinate_space: str = "pixel"
    raw: Any = None


class OCRAdapter(ABC):
    model_id: str

    @abstractmethod
    def status(self) -> ModelStatus:
        raise NotImplementedError

    @abstractmethod
    def recognize(self, image_path: Path, options: dict[str, Any]) -> OCRResult:
        raise NotImplementedError
