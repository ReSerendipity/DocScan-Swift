from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers import make_pdf


@pytest.fixture
def two_page_pdf(tmp_path: Path):
    path = tmp_path / "two-page-scan.pdf"
    pages = [(240, 160, (245, 245, 245)), (160, 240, (230, 230, 230))]
    data = make_pdf(path, pages)
    return {"path": path, "data": data, "sizes": [(240, 160), (160, 240)]}
