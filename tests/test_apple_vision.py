"""Tests for the Apple Vision (ocrmac) OCR engine adapter."""

from PIL import Image

from kindle2pdf.models import OcrWord, PageMode, Rect
from kindle2pdf.ocr import apple_vision
from kindle2pdf.ocr.apple_vision import (
    AppleVisionEngine,
    normalized_to_rect,
    sort_reading_order,
)


class TestNormalizedToRect:
    """Test conversion from Vision's normalized bottom-left bbox to px top-left Rect."""

    def test_known_example(self) -> None:
        """bbox=(0.1,0.8,0.2,0.1), W=200,H=100 -> Rect(x=20,y=10,width=40,height=10)."""
        rect = normalized_to_rect((0.1, 0.8, 0.2, 0.1), img_width=200, img_height=100)

        assert rect == Rect(x=20, y=10, width=40, height=10)

    def test_origin_bbox(self) -> None:
        """A bbox anchored at the bottom-left of the image maps to the bottom-left in px."""
        rect = normalized_to_rect((0.0, 0.0, 0.1, 0.1), img_width=100, img_height=100)

        # height=0.1*100=10; y_px = (1.0 - 0.0 - 0.1) * 100 = 90
        assert rect == Rect(x=0, y=90, width=10, height=10)

    def test_top_left_bbox(self) -> None:
        """A bbox anchored at the top of the image (in Vision coords) maps to y=0 in px."""
        rect = normalized_to_rect((0.0, 0.9, 0.1, 0.1), img_width=100, img_height=100)

        # y_px = (1.0 - 0.9 - 0.1) * 100 = 0
        assert rect == Rect(x=0, y=0, width=10, height=10)

    def test_thin_bbox_width_height_clamped_to_one(self) -> None:
        """Width and height must be clamped to a minimum of 1 px, per data-contracts §1.

        A very thin bbox (e.g., 0.001 normalized) can round to 0, which
        would violate the requirement that OCR bboxes have positive extent.
        """
        # bbox=(0.5, 0.5, 0.001, 0.001), W=200, H=100
        # Without clamping: width_px=round(0.001*200)=0, height_px=round(0.001*100)=0
        # With clamping: width_px=max(1, 0)=1, height_px=max(1, 0)=1
        rect = normalized_to_rect((0.5, 0.5, 0.001, 0.001), img_width=200, img_height=100)

        assert rect.width == 1
        assert rect.height == 1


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
        would chain: avg(0,20)=10, diff(40,10)=30, so 40 would merge.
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


class TestAppleVisionEngine:
    """Test the AppleVisionEngine adapter, with _recognize_raw monkeypatched."""

    def test_init_default_languages(self) -> None:
        engine = AppleVisionEngine()
        assert engine.languages == ["ja-JP", "en-US"]

    def test_init_custom_languages(self) -> None:
        engine = AppleVisionEngine(languages=["en-US"])
        assert engine.languages == ["en-US"]

    def test_recognize_converts_and_sorts_words(self, monkeypatch) -> None:
        """recognize() converts raw ocrmac tuples to OcrWords and applies reading-order sort."""
        image = Image.new("RGB", (200, 100))

        # (text, confidence, bbox) — bbox normalized, bottom-left origin (Vision format).
        raw_results = [
            ("Left2", 0.81, (0.05, 0.1, 0.1, 0.1)),
            ("Right1", 0.91, (0.8, 0.85, 0.1, 0.1)),
            ("Left1", 0.82, (0.05, 0.85, 0.1, 0.1)),
            ("Right2", 0.92, (0.8, 0.1, 0.1, 0.1)),
        ]

        def fake_recognize_raw(img, languages):
            assert img is image
            assert languages == ["ja-JP", "en-US"]
            return raw_results

        monkeypatch.setattr(apple_vision, "_recognize_raw", fake_recognize_raw)

        engine = AppleVisionEngine()
        result = engine.recognize(image, PageMode.VERTICAL)

        assert [w.text for w in result.words] == ["Right1", "Right2", "Left1", "Left2"]

        right1 = result.words[0]
        assert right1.bbox == Rect(x=160, y=5, width=20, height=10)
        assert right1.confidence == 0.91

    def test_recognize_uses_custom_languages(self, monkeypatch) -> None:
        image = Image.new("RGB", (100, 100))
        captured = {}

        def fake_recognize_raw(img, languages):
            captured["languages"] = languages
            return []

        monkeypatch.setattr(apple_vision, "_recognize_raw", fake_recognize_raw)

        engine = AppleVisionEngine(languages=["en-US"])
        engine.recognize(image, PageMode.HORIZONTAL)

        assert captured["languages"] == ["en-US"]

    def test_recognize_empty_result(self, monkeypatch) -> None:
        image = Image.new("RGB", (100, 100))

        monkeypatch.setattr(apple_vision, "_recognize_raw", lambda img, languages: [])

        engine = AppleVisionEngine()
        result = engine.recognize(image, PageMode.HORIZONTAL)

        assert result.words == []
