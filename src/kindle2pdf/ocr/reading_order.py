"""Reading-order sorting for OCR words, shared across OCR engine backends.

Extracted from ocr/apple_vision.py: sort_reading_order is a pure function
with no dependency on ocrmac/Vision, so it is shared as-is by any OCR engine
(Apple Vision on macOS, winocr/yomitoku on Windows) that needs to arrange
recognized words into natural reading order for a given page mode.
"""

from kindle2pdf.models import OcrWord, PageMode

# Words are grouped into the same reading-order column when their bbox x
# coordinates (in px) differ by no more than this tolerance. Kindle page
# text rarely aligns to a single pixel column, so a small tolerance absorbs
# per-character jitter from the recognizer without merging distinct columns.
_COLUMN_TOLERANCE_PX = 30


def sort_reading_order(words: list[OcrWord], mode: PageMode) -> list[OcrWord]:
    """Sort OCR words into natural reading order for the given page mode.

    Args:
        words: OCR words to sort, with px/top-left-origin bboxes.
        mode: HORIZONTAL (left-to-right, top-to-bottom) or VERTICAL
            (right-to-left columns, top-to-bottom within a column) reading
            order, matching Japanese vertical typesetting used by Kindle.

    Returns:
        A new list of words in reading order. Empty input returns empty output.
    """
    if not words:
        return []

    if mode == PageMode.HORIZONTAL:
        return sorted(words, key=lambda w: (w.bbox.y, w.bbox.x))

    # VERTICAL: group words into columns by x position (tolerating small
    # jitter), then order columns right-to-left and words top-to-bottom
    # within each column.
    #
    # Use anchor-based grouping (column's first word's bbox.x) to prevent
    # chaining: if column anchor is at x=0, tolerance is 30, then x=20
    # groups with it (diff=20<=30), but x=40 does not (diff=40>30).
    # Moving-average grouping would chain: avg(0,20)=10, diff(40,10)=30,
    # so 40 would incorrectly merge.
    columns: list[list[OcrWord]] = []
    for word in sorted(words, key=lambda w: w.bbox.x):
        for column in columns:
            column_anchor_x = column[0].bbox.x
            if abs(word.bbox.x - column_anchor_x) <= _COLUMN_TOLERANCE_PX:
                column.append(word)
                break
        else:
            columns.append([word])

    columns.sort(key=lambda column: column[0].bbox.x, reverse=True)

    result: list[OcrWord] = []
    for column in columns:
        result.extend(sorted(column, key=lambda w: w.bbox.y))
    return result
