"""Tests for reading_order: reading-order sorting for HORIZONTAL/VERTICAL page modes.

Moved from tests/test_apple_vision.py when sort_reading_order was extracted
into its own pure module (kindle2pdf.ocr.reading_order) so it could be shared
without depending on the macOS-only ocrmac import.
"""

from kindle2pdf.models import OcrWord, PageMode, Rect
from kindle2pdf.ocr.reading_order import sort_reading_order


class TestSortReadingOrder:
    """Test reading-order sorting for HORIZONTAL and VERTICAL page modes."""

    def test_empty_list_returns_empty(self) -> None:
        assert sort_reading_order([], PageMode.HORIZONTAL) == []
        assert sort_reading_order([], PageMode.VERTICAL) == []

    def test_horizontal_sorts_top_to_bottom_left_to_right(self) -> None:
        """HORIZONTAL: sort key is (bbox.y, bbox.x) ascending."""
        word_bottom_right = OcrWord(text="D", bbox=Rect(x=50, y=50, width=10, height=10), confidence=0.9)
        word_bottom_left = OcrWord(text="C", bbox=Rect(x=0, y=50, width=10, height=10), confidence=0.9)
        word_top_right = OcrWord(text="B", bbox=Rect(x=50, y=0, width=10, height=10), confidence=0.9)
        word_top_left = OcrWord(text="A", bbox=Rect(x=0, y=0, width=10, height=10), confidence=0.9)

        words = [word_bottom_right, word_bottom_left, word_top_right, word_top_left]
        result = sort_reading_order(words, PageMode.HORIZONTAL)

        assert [w.text for w in result] == ["A", "B", "C", "D"]

    def test_vertical_sorts_right_column_first_then_top_to_bottom(self) -> None:
        """VERTICAL: right column before left column; within a column, top before bottom."""
        left_top = OcrWord(text="L-top", bbox=Rect(x=10, y=10, width=20, height=10), confidence=0.9)
        left_bottom = OcrWord(text="L-bottom", bbox=Rect(x=10, y=100, width=20, height=10), confidence=0.9)
        right_top = OcrWord(text="R-top", bbox=Rect(x=200, y=10, width=20, height=10), confidence=0.9)
        right_bottom = OcrWord(text="R-bottom", bbox=Rect(x=200, y=100, width=20, height=10), confidence=0.9)

        # Deliberately scrambled input order.
        words = [left_bottom, right_top, left_top, right_bottom]
        result = sort_reading_order(words, PageMode.VERTICAL)

        assert [w.text for w in result] == ["R-top", "R-bottom", "L-top", "L-bottom"]

    def test_vertical_prevents_chaining_at_tolerance_boundary(self) -> None:
        """VERTICAL: prevent chaining across tolerance boundary with anchor-based grouping.

        With column anchors (first word's bbox.x), differences at the
        tolerance boundary do not chain. For tolerance=30: words at x=0
        and x=20 group together (diff=20 <= 30), but x=40 stays separate
        (diff from anchor x=0 is 40 > 30). Older moving-average approach
        would chain: avg(0,20)=10, diff(40,10)=30, so 40 would incorrectly
        merge.
        """
        w_x0_top = OcrWord(text="A@0", bbox=Rect(x=0, y=10, width=10, height=10), confidence=0.9)
        w_x20_top = OcrWord(text="B@20", bbox=Rect(x=20, y=10, width=10, height=10), confidence=0.9)
        w_x40_top = OcrWord(text="C@40", bbox=Rect(x=40, y=10, width=10, height=10), confidence=0.9)

        words = [w_x20_top, w_x40_top, w_x0_top]
        result = sort_reading_order(words, PageMode.VERTICAL)

        # x=40 is beyond anchor x=0 + tolerance=30, so it forms a separate column.
        # Thus: column@x=40 (right), then column@x=0 (contains x=0,x=20, left).
        assert [w.text for w in result] == ["C@40", "A@0", "B@20"]

    def test_vertical_tolerance_boundary_exactly_at_30(self) -> None:
        """VERTICAL: words at exactly tolerance distance (30 px) are still grouped."""
        w_x0 = OcrWord(text="A", bbox=Rect(x=0, y=10, width=10, height=10), confidence=0.9)
        w_x30 = OcrWord(text="B", bbox=Rect(x=30, y=10, width=10, height=10), confidence=0.9)

        words = [w_x30, w_x0]
        result = sort_reading_order(words, PageMode.VERTICAL)

        # diff(x=30, anchor x=0) = 30, which is exactly at tolerance, so they group.
        assert [w.text for w in result] == ["A", "B"]
