"""Tests for the Windows OCR engine adapter (winocr for HORIZONTAL, yomitoku for VERTICAL).

Mirrors tests/test_apple_vision.py's structure:
- winocr_lines_to_words / yomitoku_items_to_words are pure functions tested
  directly, converting each backend's raw per-word data into OcrWords.
- _recognize_winocr_raw / _recognize_yomitoku_raw are glue, exercised here
  via fake `winocr`/`yomitoku` modules injected into sys.modules (mirroring
  the ocrmac-faking technique in test_apple_vision.py), so no real Windows
  OCR API or ONNX model ever runs in this suite.
- WindowsOcrEngine.recognize is tested with both raw-dispatch functions
  monkeypatched, verifying the mode -> backend routing and reading-order sort.

winocr's exact result shape (a "picklified" nested dict: {"lines": [{"words":
[{"text", "bounding_rect": {"x","y","width","height"}}]}]}) and its
AssertionError-on-unsupported-language behavior were confirmed empirically
against the installed winocr==0.0.15 (see kindle2pdf's stage-6 report).
yomitoku's API (OCR(device=...), __call__(bgr_ndarray) -> (OCRSchema, vis),
OCRSchema.words: list[WordPrediction] with .points/.content/.rec_score) was
confirmed by reading yomitoku's pinned GitHub source (not installed in this
environment); real end-to-end behavior against a vertical Kindle page remains
実機検証対象.
"""

import sys
import types

import pytest
from PIL import Image

from kindle2pdf.models import OcrWord, PageMode, Rect
from kindle2pdf.ocr import windows_ocr
from kindle2pdf.ocr.windows_ocr import (
    WindowsOcrEngine,
    winocr_lines_to_words,
    yomitoku_items_to_words,
)


class TestWinocrLinesToWords:
    """Pure: winocr's raw (text, (x, y, w, h)) tuples -> OcrWords."""

    def test_empty_raw_returns_empty(self):
        assert winocr_lines_to_words([]) == []

    def test_single_word_converts_with_confidence_one(self):
        """Windows.Media.Ocr exposes no per-word confidence, so confidence
        is always fixed at 1.0."""
        raw = [("Hello", (10, 20, 30, 40))]

        words = winocr_lines_to_words(raw)

        assert words == [
            OcrWord(text="Hello", bbox=Rect(x=10, y=20, width=30, height=40), confidence=1.0)
        ]

    def test_multiple_words_preserve_order(self):
        raw = [("A", (0, 0, 5, 5)), ("B", (10, 0, 5, 5))]

        words = winocr_lines_to_words(raw)

        assert [w.text for w in words] == ["A", "B"]

    def test_zero_width_or_height_clamped_to_one_px(self):
        """Matches the same data-contract §1 guarantee normalized_to_rect
        enforces for Apple Vision bboxes: a Rect must have positive extent."""
        raw = [("X", (0, 0, 0, 0))]

        words = winocr_lines_to_words(raw)

        assert words[0].bbox.width == 1
        assert words[0].bbox.height == 1


class TestYomitokuItemsToWords:
    """Pure: yomitoku's raw (content, quad, rec_score) tuples -> OcrWords
    (quad collapsed to its axis-aligned bounding Rect)."""

    def test_empty_items_returns_empty(self):
        assert yomitoku_items_to_words([]) == []

    def test_axis_aligned_quad_converts_to_matching_rect(self):
        quad = [(10, 20), (40, 20), (40, 60), (10, 60)]

        words = yomitoku_items_to_words([("縦書き", quad, 0.95)])

        assert words == [
            OcrWord(text="縦書き", bbox=Rect(x=10, y=20, width=30, height=40), confidence=0.95)
        ]

    def test_rotated_quad_collapses_to_bounding_rect(self):
        """A non-axis-aligned quad (as yomitoku may report for skewed scans)
        collapses to the min/max bounding box over its 4 points."""
        quad = [(15, 10), (30, 15), (25, 30), (10, 25)]

        words = yomitoku_items_to_words([("斜め", quad, 0.8)])

        assert words[0].bbox == Rect(x=10, y=10, width=20, height=20)

    def test_degenerate_quad_clamped_to_one_px(self):
        """A zero-extent quad (all 4 points identical) must not violate
        Rect's positive-extent guarantee."""
        quad = [(5, 5), (5, 5), (5, 5), (5, 5)]

        words = yomitoku_items_to_words([("点", quad, 0.5)])

        assert words[0].bbox.width == 1
        assert words[0].bbox.height == 1

    def test_confidence_uses_rec_score(self):
        quad = [(0, 0), (10, 0), (10, 10), (0, 10)]

        words = yomitoku_items_to_words([("A", quad, 0.42)])

        assert words[0].confidence == 0.42


class TestRecognizeWinocrRawDispatch:
    """Tests for _recognize_winocr_raw's glue over a faked `winocr` module."""

    def _install_fake_winocr(self, monkeypatch, *, recognize_result=None, raises=None):
        calls = []

        def fake_recognize_pil_sync(img, lang):
            calls.append({"img": img, "lang": lang})
            if raises is not None:
                raise raises
            return recognize_result

        fake_module = types.ModuleType("winocr")
        fake_module.recognize_pil_sync = fake_recognize_pil_sync
        monkeypatch.setitem(sys.modules, "winocr", fake_module)
        return calls

    def test_extracts_per_word_text_and_bounding_rect(self, monkeypatch):
        picklified_result = {
            "text": "Hello World",
            "lines": [
                {
                    "text": "Hello World",
                    "words": [
                        {
                            "text": "Hello",
                            "bounding_rect": {"x": 1.0, "y": 2.0, "width": 3.0, "height": 4.0},
                        },
                        {
                            "text": "World",
                            "bounding_rect": {"x": 5.0, "y": 6.0, "width": 7.0, "height": 8.0},
                        },
                    ],
                }
            ],
        }
        calls = self._install_fake_winocr(monkeypatch, recognize_result=picklified_result)
        image = Image.new("RGB", (100, 100))

        raw = windows_ocr._recognize_winocr_raw(image, "en")

        assert raw == [("Hello", (1, 2, 3, 4)), ("World", (5, 6, 7, 8))]
        assert calls == [{"img": image, "lang": "en"}]

    def test_multiple_lines_are_flattened(self, monkeypatch):
        picklified_result = {
            "text": "A\nB",
            "lines": [
                {"text": "A", "words": [{"text": "A", "bounding_rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]},
                {"text": "B", "words": [{"text": "B", "bounding_rect": {"x": 0.0, "y": 10.0, "width": 1.0, "height": 1.0}}]},
            ],
        }
        self._install_fake_winocr(monkeypatch, recognize_result=picklified_result)
        image = Image.new("RGB", (10, 10))

        raw = windows_ocr._recognize_winocr_raw(image, "ja")

        assert [text for text, _bbox in raw] == ["A", "B"]

    def test_empty_result_returns_empty_list(self, monkeypatch):
        self._install_fake_winocr(
            monkeypatch, recognize_result={"text": "", "lines": []}
        )
        image = Image.new("RGB", (10, 10))

        assert windows_ocr._recognize_winocr_raw(image, "ja") == []

    def test_unsupported_language_raises_runtime_error_with_guidance(self, monkeypatch):
        """winocr raises a plain AssertionError when the requested language
        pack is not installed (confirmed empirically: winocr==0.0.15's own
        assertion message is hardcoded to suggest en-US regardless of which
        language was actually requested -- a quirk in winocr itself), so this
        must be translated into an actionable RuntimeError naming the
        correct Add-WindowsCapability guidance."""
        self._install_fake_winocr(
            monkeypatch, raises=AssertionError('Add-WindowsCapability -Online -Name "Language.OCR~~~en-US~0.0.1.0"')
        )
        image = Image.new("RGB", (10, 10))

        with pytest.raises(RuntimeError, match="Add-WindowsCapability"):
            windows_ocr._recognize_winocr_raw(image, "ja")


class TestRecognizeYomitokuRawDispatch:
    """Tests for _recognize_yomitoku_raw's glue over a faked `yomitoku` module."""

    class _FakeWord:
        def __init__(self, content, points, rec_score):
            self.content = content
            self.points = points
            self.rec_score = rec_score

    class _FakeOCRResult:
        def __init__(self, words):
            self.words = words

    def _install_fake_yomitoku(self, monkeypatch, *, words=None):
        words = words if words is not None else []
        constructed = []
        call_args = []

        class FakeOCR:
            def __init__(self, device=None, **kwargs):
                constructed.append({"device": device, **kwargs})

            def __call__(self, img):
                call_args.append(img)
                return self._FakeOCRResult(words), None

        # Bind the outer test's _FakeOCRResult onto the fake class so
        # __call__ can build it without a forward-reference issue.
        FakeOCR._FakeOCRResult = staticmethod(self._FakeOCRResult)

        fake_module = types.ModuleType("yomitoku")
        fake_module.OCR = FakeOCR
        monkeypatch.setitem(sys.modules, "yomitoku", fake_module)
        monkeypatch.setattr(windows_ocr, "_yomitoku_analyzers", {})

        return constructed, call_args

    def test_extracts_content_points_and_rec_score(self, monkeypatch):
        fake_words = [
            self._FakeWord("縦書き", [[10, 10], [40, 10], [40, 60], [10, 60]], 0.9)
        ]
        self._install_fake_yomitoku(monkeypatch, words=fake_words)
        image = Image.new("RGB", (100, 100))

        raw = windows_ocr._recognize_yomitoku_raw(image, "parseq-small")

        assert raw == [("縦書き", [(10, 10), (40, 10), (40, 60), (10, 60)], 0.9)]

    def test_constructs_analyzer_with_cpu_device_and_model_name(self, monkeypatch):
        """yomitoku.OCR's own default device is "cuda"; this Windows
        deployment ships CPU-only torch wheels, so device="cpu" must be
        passed explicitly or construction/inference would fail outright.
        model_name is passed via configs.text_recognizer.model_name so the
        caller (WindowsOcrEngine's vertical_model_name) controls which
        recognizer weights are loaded -- see _VERTICAL_RECOGNIZER_MODELS."""
        constructed, _calls = self._install_fake_yomitoku(monkeypatch, words=[])
        image = Image.new("RGB", (10, 10))

        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")

        assert constructed == [
            {
                "device": "cpu",
                "configs": {"text_recognizer": {"model_name": "parseq-small"}},
            }
        ]

    def test_analyzer_instance_is_cached_across_calls_with_same_model(self, monkeypatch):
        """Model loading is expensive -- the analyzer must be constructed
        once per model name and reused, not rebuilt per page."""
        constructed, _calls = self._install_fake_yomitoku(monkeypatch, words=[])
        image = Image.new("RGB", (10, 10))

        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")
        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")

        assert len(constructed) == 1

    def test_different_model_names_construct_separate_cached_analyzers(self, monkeypatch):
        """Caching must be keyed by model_name, not a single slot -- otherwise
        switching --ocr-quality speed<->accuracy mid-process (e.g. across
        separate CLI invocations sharing a long-lived process) would silently
        keep returning the first-loaded model instead of the requested one."""
        constructed, _calls = self._install_fake_yomitoku(monkeypatch, words=[])
        image = Image.new("RGB", (10, 10))

        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")
        windows_ocr._recognize_yomitoku_raw(image, "parseq-large-v4_1")
        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")

        assert len(constructed) == 2

    def test_pil_image_converted_to_bgr_numpy_array(self, monkeypatch):
        """yomitoku.OCR.__call__ expects a cv2-style BGR numpy array, not a
        PIL Image (confirmed against yomitoku's ocr.py source docstring)."""
        import numpy as np

        _constructed, calls = self._install_fake_yomitoku(monkeypatch, words=[])
        image = Image.new("RGB", (2, 2))
        image.putpixel((0, 0), (10, 20, 30))

        windows_ocr._recognize_yomitoku_raw(image, "parseq-small")

        assert len(calls) == 1
        received = calls[0]
        assert isinstance(received, np.ndarray)
        assert received.shape == (2, 2, 3)
        # RGB (10, 20, 30) must appear as BGR (30, 20, 10) at the same pixel.
        assert tuple(received[0, 0]) == (30, 20, 10)

    def test_missing_yomitoku_raises_runtime_error_with_extra_hint(self, monkeypatch):
        """When yomitoku is not installed (the default state -- it is an
        optional, torch-heavy extra), import failure must become an
        actionable RuntimeError, not a raw ImportError/ModuleNotFoundError."""
        monkeypatch.setitem(sys.modules, "yomitoku", None)
        monkeypatch.setattr(windows_ocr, "_yomitoku_analyzers", {})
        image = Image.new("RGB", (10, 10))

        with pytest.raises(RuntimeError, match="vertical-win"):
            windows_ocr._recognize_yomitoku_raw(image, "parseq-small")


class TestWindowsOcrEngine:
    """Tests for WindowsOcrEngine.recognize's mode -> backend dispatch,
    with both raw-recognize functions monkeypatched."""

    def test_init_default_language(self):
        engine = WindowsOcrEngine()
        assert engine.language == "ja"

    def test_init_custom_language(self):
        engine = WindowsOcrEngine(language="en")
        assert engine.language == "en"

    def test_init_default_vertical_model_name_is_parseq_small(self):
        """Default favors speed (~5s/page total) over the old high-accuracy
        default (~40s/page); see _VERTICAL_RECOGNIZER_MODELS for the
        benchmark backing this choice."""
        engine = WindowsOcrEngine()
        assert engine.vertical_model_name == "parseq-small"

    def test_init_custom_vertical_model_name(self):
        """--ocr-quality accuracy opts back into the old high-accuracy model."""
        engine = WindowsOcrEngine(vertical_model_name="parseq-large-v4_1")
        assert engine.vertical_model_name == "parseq-large-v4_1"

    def test_horizontal_dispatches_to_winocr_only(self, monkeypatch):
        winocr_calls = []
        yomitoku_calls = []
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_winocr_raw",
            lambda image, language: winocr_calls.append((image, language))
            or [("Hi", (0, 0, 5, 5))],
        )
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_yomitoku_raw",
            lambda image, model_name: yomitoku_calls.append((image, model_name)) or [],
        )
        engine = WindowsOcrEngine(language="en")
        image = Image.new("RGB", (10, 10))

        result = engine.recognize(image, PageMode.HORIZONTAL)

        assert [w.text for w in result.words] == ["Hi"]
        assert winocr_calls == [(image, "en")]
        assert yomitoku_calls == []

    def test_vertical_dispatches_to_yomitoku_only(self, monkeypatch):
        winocr_calls = []
        yomitoku_calls = []
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_winocr_raw",
            lambda image, language: winocr_calls.append((image, language)) or [],
        )
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_yomitoku_raw",
            lambda image, model_name: yomitoku_calls.append((image, model_name))
            or [("縦", [(0, 0), (10, 0), (10, 10), (0, 10)], 1.0)],
        )
        engine = WindowsOcrEngine()
        image = Image.new("RGB", (10, 10))

        result = engine.recognize(image, PageMode.VERTICAL)

        assert [w.text for w in result.words] == ["縦"]
        assert yomitoku_calls == [(image, "parseq-small")]
        assert winocr_calls == []

    def test_vertical_passes_custom_vertical_model_name_through(self, monkeypatch):
        """recognize() must forward the engine's configured
        vertical_model_name to the yomitoku glue, not a hardcoded default --
        otherwise --ocr-quality accuracy would have no effect."""
        yomitoku_calls = []
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_yomitoku_raw",
            lambda image, model_name: yomitoku_calls.append((image, model_name)) or [],
        )
        engine = WindowsOcrEngine(vertical_model_name="parseq-large-v4_1")
        image = Image.new("RGB", (10, 10))

        engine.recognize(image, PageMode.VERTICAL)

        assert yomitoku_calls == [(image, "parseq-large-v4_1")]

    def test_result_is_sorted_into_reading_order(self, monkeypatch):
        """recognize() must run the shared sort_reading_order, not just
        pass the raw backend order straight through."""
        image = Image.new("RGB", (300, 100))
        # Scrambled order; VERTICAL reading order is right-column-first.
        monkeypatch.setattr(
            windows_ocr,
            "_recognize_yomitoku_raw",
            lambda image, model_name: [
                ("left", [(10, 10), (30, 10), (30, 30), (10, 30)], 1.0),
                ("right", [(200, 10), (220, 10), (220, 30), (200, 30)], 1.0),
            ],
        )
        engine = WindowsOcrEngine()

        result = engine.recognize(image, PageMode.VERTICAL)

        assert [w.text for w in result.words] == ["right", "left"]
