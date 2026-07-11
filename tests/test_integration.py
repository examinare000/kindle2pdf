"""Integration test: real PdfWriter/Checkpoint/ImageOptimizer/PageDetector.

Only the true OS/OCR boundaries (screen capture, window control, OCR) are
faked; every other collaborator is the real implementation, wired through the
real Orchestrator. This guards against contract drift between modules that the
Fake-only unit tests (which reimplement each dependency's signature) cannot
detect, and confirms a real searchable PDF is produced end to end.
"""

import fitz
from PIL import Image

from kindle2pdf.checkpoint import Checkpoint
from kindle2pdf.image_optimizer import ImageOptimizer
from kindle2pdf.models import (
    OcrResult,
    OcrWord,
    PageMode,
    Rect,
    RunConfig,
    ScreenRegion,
)
from kindle2pdf.ocr.base import FakeOcrEngine
from kindle2pdf.orchestrator import Orchestrator
from kindle2pdf.page_detector import PageDetector
from kindle2pdf.pdf_writer import PdfWriter


class FakeKindle:
    """Models a Kindle window: capture() returns the current page image; the
    page only advances when turn_page() is called (clamped to the last page,
    so the final page keeps showing -> natural terminal detection).

    Also stands in for the window-control side of the focus-guard contract:
    always reports itself as frontmost, since this test exercises the
    steady-state pipeline, not focus-loss recovery (covered in
    tests/test_orchestrator.py)."""

    def __init__(self, pages: list[Image.Image]) -> None:
        self._pages = pages
        self._index = 0

    def capture(self, region: ScreenRegion) -> Image.Image:
        return self._pages[min(self._index, len(self._pages) - 1)]

    def turn_page(self, method, direction, mode, click_point) -> None:
        self._index += 1

    def is_frontmost(self) -> bool:
        return True

    def ensure_frontmost(self) -> bool:
        return True

    def activate(self) -> None:
        pass

    def park_cursor(self, region: ScreenRegion) -> None:
        pass


def test_end_to_end_produces_searchable_pdf_and_clears_checkpoint(tmp_path):
    # Three visually-distinct pages sized so px == pt (scale factor 1.0).
    pages = [
        Image.new("RGB", (200, 300), color)
        for color in ((10, 10, 10), (20, 20, 20), (30, 30, 30))
    ]
    kindle = FakeKindle(pages)

    ocr_word = OcrWord(text="検索可能テスト", bbox=Rect(x=10, y=10, width=120, height=20), confidence=0.9)
    ocr = FakeOcrEngine(OcrResult(words=[ocr_word]))

    output_pdf = tmp_path / "統合本.pdf"
    checkpoint_path = tmp_path / ".統合本.checkpoint.json"

    orchestrator = Orchestrator(
        capturer=kindle,
        detector=PageDetector(threshold=0.02),
        ocr=ocr,
        optimizer=ImageOptimizer(),
        pdf=PdfWriter(output_pdf),
        window=kindle,
        checkpoint=Checkpoint(checkpoint_path),
        region=ScreenRegion(x=0, y=0, width=200, height=300),
        sleep=lambda _seconds: None,
        max_stabilize_polls=2,
    )

    config = RunConfig(
        mode=PageMode.VERTICAL,
        title="統合本",
        output_dir=str(tmp_path),
        max_pages=10,
        stop_after=2,
        # This test verifies searchable-text/checkpoint-clear behavior, not
        # the colophon-drop feature (covered in test_orchestrator.py); with
        # the new drop_last_page=True default, this run's natural
        # termination would otherwise drop page 3, breaking the page_count
        # assertion below for a reason unrelated to what this test checks.
        drop_last_page=False,
    )

    orchestrator.run(config)

    # A real, three-page PDF exists with extractable Japanese text.
    assert output_pdf.exists()
    doc = fitz.open(output_pdf)
    try:
        assert doc.page_count == 3
        assert "検索可能テスト" in doc[0].get_text()
    finally:
        doc.close()

    # The completed book cleared its checkpoint (fresh Checkpoint reads zero).
    # This also covers Track B's page-turn lookahead (mark_in_flight() before
    # turn_page(), record() after add_page()): a normal run must not leave
    # the in_flight marker dangling once every page is safely committed.
    final_checkpoint = Checkpoint(checkpoint_path)
    assert final_checkpoint.pages_done() == 0
    assert final_checkpoint.in_flight_sha() is None
    assert not checkpoint_path.exists()
