"""Tests for PdfWriter."""

import io
import random

import fitz
from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, OptimizeConfig, PageMode, Rect
from kindle2pdf.pdf_writer import PdfWriter, compact_pdf, insert_spec_for


def _make_image_bytes(
    size: tuple[int, int] = (100, 100), color: tuple[int, int, int] = (255, 0, 0)
) -> bytes:
    """Create a small PNG image and return its encoded bytes."""
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_noisy_image_bytes(size: tuple[int, int] = (300, 300)) -> bytes:
    """Create a PNG of Gaussian noise, which compresses poorly under lossless
    PNG but well under lossy JPEG -- used to make recompression's size
    reduction observable and deterministic in tests."""
    img = Image.effect_noise(size, 50).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_ocr_result(text: str = "検索可能", bbox: Rect | None = None) -> OcrResult:
    """Create an OcrResult with a single Japanese word."""
    if bbox is None:
        bbox = Rect(x=10, y=10, width=80, height=20)
    return OcrResult(words=[OcrWord(text=text, bbox=bbox, confidence=0.99)])


# Deterministic pseudo-random kanji picker (fixed seed) for
# _make_dense_kanji_ocr_result, kept separate from the stdlib `random` module
# state so tests remain order-independent and reproducible.
_KANJI_POOL = list(
    "吾輩は猫である名前はまだ無い春はあけぼのやうやう白くなりゆく"
    "山際すこし明かりて紫だちたる雲細くたなびきたる"
)


def _make_dense_kanji_ocr_result(page_index: int, n_words: int = 30) -> OcrResult:
    """Create an OcrResult with many words drawn from a varied kanji pool.

    Real book pages carry dozens of distinct-kanji words per page, which is
    what actually triggers fitz's CJK font-subset growth across incremental
    saves (a single repeated word does not introduce new glyphs, so it does
    not reproduce the xref-bloat bug). page_index seeds a local Random
    instance so each page gets different-but-deterministic text.
    """
    rng = random.Random(page_index)
    words = []
    for i in range(n_words):
        text = "".join(rng.choices(_KANJI_POOL, k=rng.randint(2, 6)))
        words.append(
            OcrWord(
                text=text,
                bbox=Rect(x=10 + (i % 5) * 10, y=10 + i * 20, width=80, height=18),
                confidence=0.99,
            )
        )
    return OcrResult(words=words)


class TestInsertSpecFor:
    """Tests for insert_spec_for: the pure function that decides point,
    fontsize, and rotation for a single OCR word's invisible text insertion.
    """

    def test_horizontal_mode_uses_existing_layout(self) -> None:
        """HORIZONTAL mode: unrotated, fontsize from bbox.height, origin
        at (x, y+fontsize) to place the insertion baseline below the top."""
        word = OcrWord(
            text="検索可能", bbox=Rect(x=10, y=20, width=80, height=16), confidence=0.9
        )

        point, fontsize, rotate = insert_spec_for(
            word, scale_x=1.0, scale_y=1.0, mode=PageMode.HORIZONTAL
        )

        assert fontsize == 16
        assert point == (10, 20 + 16)
        assert rotate == 0

    def test_vertical_tall_narrow_column_uses_rotated_char_pitch(self) -> None:
        """VERTICAL mode with a tall/narrow multi-char bbox (a genuine vertical
        column): fontsize is derived from height/len(text) (character pitch),
        not from bbox.width, and rotate=270 to flow the glyphs top-to-bottom."""
        # height=100pt, 4 chars -> fontsize = round(100/4) = 25
        word = OcrWord(
            text="縦書き列", bbox=Rect(x=50, y=5, width=10, height=100), confidence=0.9
        )

        point, fontsize, rotate = insert_spec_for(
            word, scale_x=1.0, scale_y=1.0, mode=PageMode.VERTICAL
        )

        assert fontsize == 25
        assert point == (50, 5)
        assert rotate == 270

    def test_vertical_mode_horizontal_label_uses_existing_layout(self) -> None:
        """VERTICAL mode but the word's bbox is wider than tall (a horizontal
        label embedded in an otherwise-vertical page, e.g. a page number):
        falls back to the HORIZONTAL layout since it is not a vertical column."""
        word = OcrWord(
            text="123", bbox=Rect(x=5, y=5, width=40, height=12), confidence=0.9
        )

        point, fontsize, rotate = insert_spec_for(
            word, scale_x=1.0, scale_y=1.0, mode=PageMode.VERTICAL
        )

        assert fontsize == 12
        assert point == (5, 5 + 12)
        assert rotate == 0

    def test_vertical_mode_single_char_uses_existing_layout(self) -> None:
        """VERTICAL mode with a single-character word (even if tall/narrow):
        a lone character has no pitch to distribute, so it uses the existing
        (non-rotated) layout rather than the column path."""
        word = OcrWord(
            text="輩", bbox=Rect(x=5, y=5, width=10, height=20), confidence=0.9
        )

        point, fontsize, rotate = insert_spec_for(
            word, scale_x=1.0, scale_y=1.0, mode=PageMode.VERTICAL
        )

        assert fontsize == 20
        assert point == (5, 5 + 20)
        assert rotate == 0

    def test_vertical_column_applies_scale_factors(self) -> None:
        """Scale factors (px->pt) are applied before the pitch/origin math."""
        # bbox height=50px * scale_y=2.0 = 100pt; 4 chars -> fontsize=25
        # x=10px * scale_x=3.0 = 30pt; point.x = 30 (no offset, same as horizontal path)
        # y=5px * scale_y=2.0 = 10pt
        word = OcrWord(
            text="縦書き列", bbox=Rect(x=10, y=5, width=5, height=50), confidence=0.9
        )

        point, fontsize, rotate = insert_spec_for(
            word, scale_x=3.0, scale_y=2.0, mode=PageMode.VERTICAL
        )

        assert fontsize == 25
        assert point == (30, 10)
        assert rotate == 270

    def test_minimum_fontsize_clamp_applies_to_column_path(self) -> None:
        """A degenerate tiny column still clamps fontsize to >= 1pt."""
        word = OcrWord(
            text="縦縦縦縦縦縦縦縦縦縦", bbox=Rect(x=0, y=0, width=1, height=1), confidence=0.9
        )

        _point, fontsize, _rotate = insert_spec_for(
            word, scale_x=1.0, scale_y=1.0, mode=PageMode.VERTICAL
        )

        assert fontsize == 1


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
            mode=PageMode.HORIZONTAL,
        )
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        text = doc[0].get_text()
        doc.close()

        assert "検索可能" in text


class TestPdfWriterVerticalColumnIntegration:
    """Integration test: a real fitz document built from multiple vertical
    OCR columns must be extractable in right-to-left reading order and
    searchable by substring."""

    def test_vertical_columns_extractable_and_searchable(self, tmp_path) -> None:
        """Build a page from two tall/narrow columns (right column first in
        the OCR word list, matching sort_reading_order's output order) and
        verify get_text contains both, right column before left, and
        search_for finds a substring within a column."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        page_px = (200, 300)
        page_pt = (150.0, 225.0)

        # Right column (higher x) first, per VERTICAL reading order.
        right_column = OcrWord(
            text="右側の列です", bbox=Rect(x=150, y=10, width=20, height=200), confidence=1.0
        )
        left_column = OcrWord(
            text="左側の列です", bbox=Rect(x=20, y=10, width=20, height=200), confidence=1.0
        )
        ocr_result = OcrResult(words=[right_column, left_column])

        writer.add_page(
            image_bytes=_make_image_bytes(page_px),
            page_size_pt=page_pt,
            ocr_result=ocr_result,
            ocr_image_px_size=page_px,
            mode=PageMode.VERTICAL,
        )
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        page = doc[0]
        text = page.get_text()

        assert "右側の列です" in text
        assert "左側の列です" in text
        assert text.index("右側の列です") < text.index("左側の列です")

        hits = page.search_for("側の列")
        doc.close()

        assert len(hits) >= 1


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
            mode=PageMode.HORIZONTAL,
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
                mode=PageMode.HORIZONTAL,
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
            mode=PageMode.HORIZONTAL,
        )
        writer.add_page(
            image_bytes=_make_image_bytes(),
            page_size_pt=(100.0, 100.0),
            ocr_result=_make_ocr_result(),
            ocr_image_px_size=(100, 100),
            mode=PageMode.HORIZONTAL,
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
                mode=PageMode.HORIZONTAL,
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
                mode=PageMode.HORIZONTAL,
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
            mode=PageMode.HORIZONTAL,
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
            mode=PageMode.HORIZONTAL,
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
                mode=PageMode.HORIZONTAL,
            )

            # After each add, reopen independently to verify incremental persistence.
            doc = fitz.open(output_path)
            assert doc.page_count == i + 1
            doc.close()

        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 5
        doc.close()


class TestPdfWriterFinalizeCleanSave:
    """Tests for finalize()'s garbage-collecting clean save.

    Each add_page() persists via incremental save (for crash durability),
    which accumulates orphaned objects in the xref table across many pages.
    finalize() must rewrite the file with garbage collection so the final
    output is not bloated by that accumulation.
    """

    def test_finalize_preserves_all_pages_text_and_metadata(self, tmp_path) -> None:
        """After finalize(), every page survives the clean-save rewrite with
        its extractable text intact, alongside the title/author metadata."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        page_count = 4
        for i in range(page_count):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(text=f"ページ{i}"),
                ocr_image_px_size=(100, 100),
                mode=PageMode.HORIZONTAL,
            )
        writer.finalize(title="テスト書籍", author="著者")

        doc = fitz.open(output_path)
        assert doc.page_count == page_count
        for i in range(page_count):
            assert f"ページ{i}" in doc[i].get_text()
        assert doc.metadata["title"] == "テスト書籍"
        assert doc.metadata["author"] == "著者"
        doc.close()

    def test_finalize_clean_save_sweeps_incremental_garbage(self, tmp_path) -> None:
        """Regression guard for the xref-bloat bug: after many incremental
        add_page() saves, the finalized file's xref table must not carry
        forward the orphaned objects those incremental saves accumulated.

        Each page carries many distinct-kanji OCR words (not just one), which
        is what actually triggers the bloat in production: fitz's CJK font
        subsetting appends a new font object on nearly every incremental save
        as new glyphs are encountered, rather than updating one in place. A
        single-word-per-page fixture does not reproduce this growth, so this
        test deliberately mirrors a real book page's word density.

        Each page legitimately needs a handful of PDF objects (page dict,
        content stream, image XObject, font references, etc.), so allow a
        generous per-page budget -- but far below the unbounded growth an
        uncollected incremental-save chain produces.
        """
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        page_count = 15
        for i in range(page_count):
            writer.add_page(
                image_bytes=_make_image_bytes((600, 800)),
                page_size_pt=(450.0, 600.0),
                ocr_result=_make_dense_kanji_ocr_result(i),
                ocr_image_px_size=(600, 800),
                mode=PageMode.HORIZONTAL,
            )
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        xref_count = doc.xref_length()
        doc.close()

        max_reasonable_xrefs = page_count * 10
        assert xref_count <= max_reasonable_xrefs, (
            f"xref_length()={xref_count} exceeds budget "
            f"{max_reasonable_xrefs} for {page_count} pages -- "
            "incremental-save garbage was not cleaned up by finalize()"
        )


class TestPdfWriterDropLastPage:
    """Tests for drop_last_page(): removes the physical last page in-memory,
    persisted only once finalize() is subsequently called (see
    Orchestrator.run(), which invokes this only on natural end-of-book)."""

    def test_drop_last_page_reduces_in_memory_page_count(self, tmp_path) -> None:
        """page_count() reflects the removal immediately, before finalize()."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        for i in range(3):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(text=f"ページ{i}"),
                ocr_image_px_size=(100, 100),
                mode=PageMode.HORIZONTAL,
            )

        writer.drop_last_page()

        assert writer.page_count() == 2

    def test_drop_last_page_persists_only_after_finalize(self, tmp_path) -> None:
        """The removal is only durable once finalize() writes the clean save;
        dropping the first two pages' text ("ページ0", "ページ1") must remain,
        while the third page's ("ページ2") must be gone."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        for i in range(3):
            writer.add_page(
                image_bytes=_make_image_bytes(),
                page_size_pt=(100.0, 100.0),
                ocr_result=_make_ocr_result(text=f"ページ{i}"),
                ocr_image_px_size=(100, 100),
                mode=PageMode.HORIZONTAL,
            )

        writer.drop_last_page()
        writer.finalize(title=None, author=None)

        doc = fitz.open(output_path)
        assert doc.page_count == 2
        assert "ページ0" in doc[0].get_text()
        assert "ページ1" in doc[1].get_text()
        doc.close()

    def test_drop_last_page_on_empty_document_does_not_raise(self, tmp_path) -> None:
        """Calling drop_last_page() before any add_page() must be a no-op."""
        output_path = tmp_path / "book.pdf"
        writer = PdfWriter(output_path)

        writer.drop_last_page()

        assert writer.page_count() == 0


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
                mode=PageMode.HORIZONTAL,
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
                mode=PageMode.HORIZONTAL,
            )

    @staticmethod
    def _expect_value_error():
        """Helper to expect ValueError in context."""
        import pytest

        return pytest.raises(ValueError)


def _build_source_pdf(
    path,
    image_bytes: bytes | None = None,
    page_px: tuple[int, int] = (100, 100),
    text: str = "検索可能",
    pages: int = 1,
) -> None:
    """Build a small PDF at `path` via PdfWriter, for use as compact_pdf input.

    Each page reuses the same image/text so tests can assert on page_count
    and per-page get_text() without needing distinct fixtures per page.
    """
    writer = PdfWriter(path)
    for i in range(pages):
        writer.add_page(
            image_bytes=image_bytes if image_bytes is not None else _make_image_bytes(page_px),
            page_size_pt=(page_px[0] * 0.75, page_px[1] * 0.75),
            ocr_result=_make_ocr_result(text=f"{text}{i}" if pages > 1 else text),
            ocr_image_px_size=page_px,
            mode=PageMode.HORIZONTAL,
        )
    writer.finalize(title=None, author=None)


class TestCompactPdf:
    """Tests for compact_pdf: garbage-collect + optional image recompression
    of an already-generated PDF, without touching the invisible text layer."""

    def test_preserves_page_count_and_text(self, tmp_path) -> None:
        """page_count and per-page extractable text survive compaction."""
        input_path = tmp_path / "input.pdf"
        output_path = tmp_path / "output.pdf"
        _build_source_pdf(input_path, pages=3)

        compact_pdf(
            input_path,
            output_path,
            recompress=True,
            optimize_config=OptimizeConfig(enabled=True, jpeg_quality=80),
        )

        doc = fitz.open(output_path)
        assert doc.page_count == 3
        texts = [doc[i].get_text() for i in range(3)]
        doc.close()

        for i, text in enumerate(texts):
            assert f"検索可能{i}" in text

    def test_recompress_true_converts_image_to_jpeg(self, tmp_path) -> None:
        """recompress=True re-encodes the embedded display image as JPEG."""
        input_path = tmp_path / "input.pdf"
        output_path = tmp_path / "output.pdf"
        _build_source_pdf(input_path)

        compact_pdf(
            input_path,
            output_path,
            recompress=True,
            optimize_config=OptimizeConfig(enabled=True, jpeg_quality=80),
        )

        doc = fitz.open(output_path)
        xref = doc[0].get_images(full=True)[0][0]
        ext = doc.extract_image(xref)["ext"]
        doc.close()

        assert ext == "jpeg"

    def test_recompress_false_keeps_original_png_format(self, tmp_path) -> None:
        """recompress=False performs garbage collection only; image format
        (PNG, as produced by PdfWriter's original capture pipeline) is
        untouched."""
        input_path = tmp_path / "input.pdf"
        output_path = tmp_path / "output.pdf"
        _build_source_pdf(input_path)

        compact_pdf(
            input_path,
            output_path,
            recompress=False,
            optimize_config=OptimizeConfig(enabled=False),
        )

        doc = fitz.open(output_path)
        assert doc.page_count == 1
        text = doc[0].get_text()
        xref = doc[0].get_images(full=True)[0][0]
        ext = doc.extract_image(xref)["ext"]
        doc.close()

        assert "検索可能" in text
        assert ext == "png"

    def test_recompress_true_reduces_file_size(self, tmp_path) -> None:
        """A page whose display image is lossless-PNG-hostile noise shrinks
        measurably once recompressed to JPEG."""
        input_path = tmp_path / "input.pdf"
        output_path = tmp_path / "output.pdf"
        noisy_png = _make_noisy_image_bytes((300, 300))
        _build_source_pdf(input_path, image_bytes=noisy_png, page_px=(300, 300))

        compact_pdf(
            input_path,
            output_path,
            recompress=True,
            optimize_config=OptimizeConfig(enabled=True, jpeg_quality=80),
        )

        assert output_path.stat().st_size < input_path.stat().st_size
