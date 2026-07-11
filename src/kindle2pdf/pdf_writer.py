"""PDF writer that composes a searchable PDF page by page.

Each page places the original capture image as the visible display layer and
overlays the OCR text as an invisible text layer, so the resulting PDF is
searchable/copyable while preserving the original page layout (ADR-003).
"""

import io
import os
from pathlib import Path

import fitz
from PIL import Image

from kindle2pdf.image_optimizer import ImageOptimizer
from kindle2pdf.models import OcrResult, OcrWord, OptimizeConfig, PageMode

# Builtin CJK font name for fitz.Page.insert_text/insert_textbox. PyMuPDF ships
# this font internally, so no external font file is required, and it is what
# makes Japanese text extractable via get_text() after an invisible insertion
# (verified via PoC; see ADR-003).
_CJK_FONTNAME = "japan"

# render_mode=3 draws text with neither fill nor stroke, i.e. invisible while
# still being present in the PDF's text layer for search/copy/extraction.
_INVISIBLE_RENDER_MODE = 3

# Minimum clamp (pt) for font size and glyph placement so that extreme
# px->pt downscaling never produces a zero-sized (and thus invalid) insertion.
_MIN_PT = 1


def insert_spec_for(
    word: OcrWord, scale_x: float, scale_y: float, mode: PageMode
) -> tuple[tuple[float, float], int, int]:
    """Decide the insertion point, font size, and rotation for one OCR word.

    A vertical Japanese column (tall/narrow bbox, multiple characters, in
    VERTICAL mode) needs a different layout than a horizontal line of text:
    the glyphs must flow top-to-bottom, and the font size must match the
    column's actual character pitch (height / char count) rather than the
    column's width. Sizing from bbox width would make glyph advances exceed
    the real character pitch, pushing later characters past the page edge
    and truncating the tail of the column -- confirmed via PoC, where the
    pitch-based approach was the only one that produced fully extractable,
    searchable text for vertical columns.

    Under rotate=270, glyphs extend from the baseline in the +x direction,
    so the origin is placed at bbox.x without additional offset (same as
    the horizontal path), allowing glyphs to flow within the column's bounds.

    A horizontal label embedded in an otherwise-vertical page (e.g. a page
    number) or a single-character word has no meaningful "pitch" to derive,
    so both fall back to the ordinary horizontal layout.

    Args:
        word: OCR word with a px, top-left-origin bbox.
        scale_x: px -> pt horizontal scale factor.
        scale_y: px -> pt vertical scale factor.
        mode: Page orientation mode (VERTICAL or HORIZONTAL).

    Returns:
        ((x_pt, y_pt), fontsize_pt, rotate) where rotate is a
        fitz.Page.insert_text rotate value (0 or 270).
    """
    bbox = word.bbox
    is_vertical_column = (
        mode == PageMode.VERTICAL and bbox.height > bbox.width and len(word.text) > 1
    )

    if is_vertical_column:
        height_pt = bbox.height * scale_y
        fontsize = max(_MIN_PT, round(height_pt / len(word.text)))
        point = (round(bbox.x * scale_x), round(bbox.y * scale_y))
        return point, fontsize, 270

    fontsize = max(_MIN_PT, round(bbox.height * scale_y))
    # insert_text's origin is the baseline-left of the first glyph, while
    # bbox.y is the top of the word's box, so the baseline is offset down
    # by the (clamped) font size.
    point = (round(bbox.x * scale_x), round(bbox.y * scale_y) + fontsize)
    return point, fontsize, 0


class PdfWriter:
    """Builds a searchable PDF by appending image + invisible-text pages."""

    def __init__(self, output_path: Path, resume: bool = False) -> None:
        """Create a new PdfWriter.

        Args:
            output_path: Destination PDF path.
            resume: If True and output_path already exists, reopen it and
                append further pages. If the file does not exist, behaves
                like a fresh document.
        """
        self.output_path = Path(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        if resume and self.output_path.exists():
            self._doc = fitz.open(self.output_path)
            self._file_backed = True
        else:
            self._doc = fitz.open()
            self._file_backed = False

    def add_page(
        self,
        image_bytes: bytes,
        page_size_pt: tuple[float, float],
        ocr_result: OcrResult,
        ocr_image_px_size: tuple[int, int],
        mode: PageMode,
    ) -> None:
        """Append a new page with a display-layer image and invisible OCR text.

        Args:
            image_bytes: Encoded image (PNG/JPEG) for the visible layer,
                stretched to cover the full page without letterboxing.
            page_size_pt: (width, height) of the new page in pt.
            ocr_result: OCR words (px, ocr_image_px_size-relative bboxes) to
                overlay as invisible, extractable text.
            ocr_image_px_size: (width, height) in px of the image the OCR was
                run against; used to compute the px->pt scale factor.
            mode: Page orientation mode, used to lay out vertical Japanese
                columns differently from horizontal text (see insert_spec_for).

        Raises:
            ValueError: If ocr_image_px_size width or height is zero (would
                cause division by zero in scale calculation).
        """
        page_width_pt, page_height_pt = page_size_pt
        ocr_px_width, ocr_px_height = ocr_image_px_size

        # Validate OCR image dimensions to avoid zero-division.
        if ocr_px_width <= 0 or ocr_px_height <= 0:
            raise ValueError(
                f"ocr_image_px_size must have positive width and height, "
                f"got ({ocr_px_width}, {ocr_px_height})"
            )

        page = self._doc.new_page(width=page_width_pt, height=page_height_pt)
        page.insert_image(
            fitz.Rect(0, 0, page_width_pt, page_height_pt),
            stream=image_bytes,
            keep_proportion=False,
        )

        scale_x = page_width_pt / ocr_px_width
        scale_y = page_height_pt / ocr_px_height

        for word in ocr_result.words:
            point, font_size_pt, rotate = insert_spec_for(word, scale_x, scale_y, mode)

            page.insert_text(
                point,
                word.text,
                fontsize=font_size_pt,
                fontname=_CJK_FONTNAME,
                render_mode=_INVISIBLE_RENDER_MODE,
                rotate=rotate,
            )

        # On first add_page, convert from in-memory to file-backed document
        # so that subsequent _persist() calls use incremental save.
        if not self._file_backed:
            self._doc.save(self.output_path)
            self._doc.close()
            self._doc = fitz.open(self.output_path)
            self._file_backed = True

        self._persist()

    def page_count(self) -> int:
        """Return the current number of pages in the document."""
        return self._doc.page_count

    def drop_last_page(self) -> None:
        """Remove the physical last page from the in-memory document.

        The book's colophon (奥付) at the very end is unwanted once the book
        has been fully read; deciding *whether* the last captured page is
        actually the colophon (i.e. whether natural end-of-book was reached)
        is the Orchestrator's job -- this method only provides the removal
        mechanism. No incremental/clean save is performed here: fitz's
        incremental-save format is not trusted to correctly represent a page
        deletion, so the removal only becomes durable once the caller
        subsequently calls finalize(), which performs a full clean rewrite.

        A no-op when the document has no pages, so callers don't need to
        special-case an already-empty document.
        """
        if self._doc.page_count == 0:
            return
        self._doc.delete_page(self._doc.page_count - 1)

    def finalize(self, title: str | None, author: str | None) -> None:
        """Set PDF metadata, write a garbage-collected clean save, and close.

        Every add_page() persists via incremental save (see _persist) so that
        a mid-run crash cannot lose already-written pages. But each
        incremental save only appends a delta -- most visibly, fitz rewrites
        a CJK font's subset as a brand-new object each time a page introduces
        glyphs the subset doesn't yet contain, rather than updating the
        existing object in place. Over hundreds of pages those orphaned
        deltas accumulate into a bloated xref table (observed: 142 pages ->
        4965 xrefs, 1547MB for 123MB of source images). Since finalize() is
        the one point where no further incremental append is needed, it can
        afford a full rewrite: garbage=4 drops every unreferenced object,
        clean=True sanitizes/merges content streams, and deflate=True
        recompresses streams -- eliminating the accumulated waste without
        touching a single pixel or glyph of the actual content.
        """
        metadata = dict(self._doc.metadata)
        if title is not None:
            metadata["title"] = title
        if author is not None:
            metadata["author"] = author
        self._doc.set_metadata(metadata)

        # Write the clean copy to a tmp path while the document is still
        # open (the doc handle becomes unusable after close()), then swap it
        # into place atomically so a crash mid-write never corrupts the
        # existing, already-durable output file.
        tmp_path = self.output_path.with_name(self.output_path.name + ".tmp")
        self._doc.save(tmp_path, garbage=4, deflate=True, clean=True)
        self.close()
        os.replace(tmp_path, self.output_path)

    def close(self) -> None:
        """Close the underlying document if still open. Idempotent.

        Safe to call after finalize() (already closed) and from a caller's
        `finally` block to release the fitz handle when the run raises before
        finalize() is reached.
        """
        if self._doc is not None and not self._doc.is_closed:
            self._doc.close()

    def _persist(self) -> None:
        """Save the document to disk using incremental append.

        After the first add_page(), the document is file-backed (opened from
        self.output_path), so incremental save appends changes without rewriting
        the entire file. This ensures durability and efficiency.

        If incremental save fails (e.g., on a repaired or damaged PDF),
        falls back to full save via tmp file + atomic replace.
        """
        if self._file_backed:
            # Try incremental save to append changes to the existing PDF.
            # encryption=fitz.PDF_ENCRYPT_KEEP preserves any existing encryption.
            try:
                self._doc.save(
                    self.output_path,
                    incremental=True,
                    encryption=fitz.PDF_ENCRYPT_KEEP,
                )
            except Exception:
                # Fallback to full save if incremental fails (e.g., repaired file,
                # unsupported PDF version, etc.). Use tmp+replace for atomicity.
                tmp_path = self.output_path.with_name(self.output_path.name + ".tmp")
                self._doc.save(tmp_path)
                os.replace(tmp_path, self.output_path)
        else:
            # Should not reach here: add_page() converts to file-backed before
            # calling _persist(). But provide fallback just in case.
            self._doc.save(self.output_path)


def compact_pdf(
    input_path: Path,
    output_path: Path,
    recompress: bool,
    optimize_config: OptimizeConfig,
) -> None:
    """Compact an already-generated PDF: garbage-collect unused objects and
    optionally re-encode its display images, without touching the invisible
    OCR text layer (words are never re-inserted or moved).

    Args:
        input_path: Path to the existing PDF to compact.
        output_path: Destination path for the compacted PDF. Must differ
            from input_path -- PyMuPDF cannot perform a non-incremental save
            back onto the file a document was opened from. Callers wanting
            in-place compaction should save to a temp path and atomically
            replace the original (see `cli.compact`).
        recompress: If True, every unique embedded image (deduplicated by
            xref, since the same image object can be referenced by multiple
            pages) is re-encoded via ImageOptimizer.to_bytes according to
            optimize_config. If False, only garbage collection/deflate is
            performed and images are left as-is.
        optimize_config: Passed through to ImageOptimizer.to_bytes when
            recompress is True.
    """
    doc = fitz.open(input_path)
    try:
        if recompress:
            optimizer = ImageOptimizer()
            seen_xrefs: set[int] = set()
            for page in doc:
                for image_info in page.get_images(full=True):
                    xref = image_info[0]
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)

                    extracted = doc.extract_image(xref)
                    pil_image = Image.open(io.BytesIO(extracted["image"]))
                    # Force full decode now, before the source bytes/image
                    # object go out of scope on the next loop iteration.
                    pil_image.load()

                    new_bytes, _fmt = optimizer.to_bytes(pil_image, optimize_config)
                    page.replace_image(xref, stream=new_bytes)

        doc.save(output_path, garbage=4, deflate=True, clean=True)
    finally:
        doc.close()
