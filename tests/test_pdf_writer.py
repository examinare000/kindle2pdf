"""Tests for PdfWriter."""

import io

import fitz
from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, Rect
from kindle2pdf.pdf_writer import PdfWriter


def _make_image_bytes(
    size: tuple[int, int] = (100, 100), color: tuple[int, int, int] = (255, 0, 0)
) -> bytes:
    """Create a small PNG image and return its encoded bytes."""
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_ocr_result(text: str = "検索可能", bbox: Rect | None = None) -> OcrResult:
    """Create an OcrResult with a single Japanese word."""
    if bbox is None:
        bbox = Rect(x=10, y=10, width=80, height=20)
    return OcrResult(words=[OcrWord(text=text, bbox=bbox, confidence=0.99)])


class TestPdfWriterInvisibleCjkText:
    """Tests that invisible CJK text layer is extractable after save."""

    def test_inserted_japanese_text_is_extractable(self, tmp_path) -> None:
        """A page's OCR text is extractable via get_text after reopening the saved PDF."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        image_bytes = _make_image_bytes((200, 300))
        ocr_result = _make_ocr_result("検索可能")

        writer.add_page(
            image_bytes=image_bytes,
            page_size_pt=(150.0, 225.0),
            ocr_result=ocr_result,
            ocr_image_px_size=(200, 300),
        )
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        text = doc[0].get_text()
        doc.close()

        assert "検索可能" in text


class TestPdfWriterMetadata:
    """Tests for PDF metadata handling in finalize()."""

    def test_finalize_sets_title_and_author(self, tmp_path) -> None:
        """finalize() writes Title/Author into the saved PDF metadata."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        writer.add_page(
            image_bytes=_make_image_bytes(),
            page_size_pt=(100.0, 100.0),
            ocr_result=_make_ocr_result(),
            ocr_image_px_size=(100, 100),
        )
        writer.finalize(title="テスト書籍", author="著者")

        doc = fitz.open(output_path)
        metadata = doc.metadata
        doc.close()

        assert metadata["title"] == "テスト書籍"
        assert metadata["author"] == "著者"


class TestPdfWriterPageCount:
    """Tests for page_count() and multi-page append behavior."""

    def test_page_count_matches_added_pages(self, tmp_path) -> None:
        """page_count() reflects the number of add_page() calls."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        for _ in range(3):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(),
                ocr_image_px_size=(100, 100),
            )

        assert writer.page_count() == 3

        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 3
        doc.close()


class TestPdfWriterPersistence:
    """Tests for incremental/durable persistence before finalize()."""

    def test_pages_are_durable_before_finalize(self, tmp_path) -> None:
        """After add_page calls (no finalize yet), the file on disk already reflects the pages.

        This guards against crash loss: a process crash after add_page() but
        before finalize() should not lose already-written pages.
        """
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        writer.add_page(
            image_bytes=_make_image_bytes(),
            page_size_pt=(100.0, 100.0),
            ocr_result=_make_ocr_result(),
            ocr_image_px_size=(100, 100),
        )
        writer.add_page(
            image_bytes=_make_image_bytes(),
            page_size_pt=(100.0, 100.0),
            ocr_result=_make_ocr_result(),
            ocr_image_px_size=(100, 100),
        )

        # No finalize() call yet - verify durability by reopening independently.
        doc = fitz.open(output_path)
        assert doc.page_count == 2
        doc.close()


class TestPdfWriterResumeMode:
    """Tests for resume mode (reopening an existing PDF to append)."""

    def test_resume_appends_to_existing_pdf(self, tmp_path) -> None:
        """resume=True reopens an existing PDF and appends further pages."""
        output_path = tmp_path / "book.pdf"

        writer = PdfWriter(output_path)
        for _ in range(2):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(),
                ocr_image_px_size=(100, 100),
            )
        writer.finalize(title=None, author=None)

        resumed_writer = PdfWriter(output_path, resume=True)
        assert resumed_writer.page_count() == 2

        for _ in range(2):
            resumed_writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(),
                ocr_image_px_size=(100, 100),
            )
        resumed_writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 4
        doc.close()

    def test_resume_with_missing_file_starts_fresh(self, tmp_path) -> None:
        """resume=True with a nonexistent output file behaves like a fresh document."""
        output_path = tmp_path / "does_not_exist.pdf"

        writer = PdfWriter(output_path, resume=True)
        writer.add_page(
            image_bytes=_make_image_bytes(),
            page_size_pt=(100.0, 100.0),
            ocr_result=_make_ocr_result(),
            ocr_image_px_size=(100, 100),
        )

        assert writer.page_count() == 1


class TestPdfWriterFontSizeClamping:
    """Tests for px->pt mapping edge cases around font size clamping."""

    def test_extremely_small_bbox_does_not_raise(self, tmp_path) -> None:
        """A tiny bbox that would round to 0pt font size is clamped to 1pt instead of raising."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        tiny_bbox = Rect(x=0, y=0, width=1, height=1)
        ocr_result = _make_ocr_result(text="小", bbox=tiny_bbox)

        # Should not raise despite the bbox mapping to a sub-1pt font size.
        writer.add_page(
            image_bytes=_make_image_bytes((1000, 1000)),
            page_size_pt=(1.0, 1.0),
            ocr_result=ocr_result,
            ocr_image_px_size=(1000, 1000),
        )
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 1
        # Even though clamped to 1pt, the text must be extractable and present.
        text = doc[0].get_text()
        doc.close()

        assert "小" in text


class TestPdfWriterIncrementalPersistence:
    """Tests for incremental persistence with many pages."""

    def test_multiple_pages_incremental_durability(self, tmp_path) -> None:
        """Many add_page calls persist incrementally, with durability between each add."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        for i in range(5):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(text=f"Page{i}"),
                ocr_image_px_size=(100, 100),
            )

            # After each add, reopen independently to verify incremental persistence.
            doc = fitz.open(output_path)
            assert doc.page_count == i + 1
            doc.close()

        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 5
        doc.close()


class TestPdfWriterZeroDimensionValidation:
    """Tests for validation of zero dimensions in OCR image size."""

    def test_zero_width_raises_value_error(self, tmp_path) -> None:
        """ocr_image_px_size with width=0 raises ValueError before processing."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        with self._expect_value_error():
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(),
                ocr_image_px_size=(0, 100),  # Zero width
            )

    def test_zero_height_raises_value_error(self, tmp_path) -> None:
        """ocr_image_px_size with height=0 raises ValueError before processing."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        with self._expect_value_error():
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(),
                ocr_image_px_size=(100, 0),  # Zero height
            )

    @staticmethod
    def _expect_value_error():
        """Helper to expect ValueError in context."""
        import pytest

        return pytest.raises(ValueError)
