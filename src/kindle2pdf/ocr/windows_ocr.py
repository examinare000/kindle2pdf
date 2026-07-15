"""Windows OCR engine adapter: winocr (Windows.Media.Ocr) for HORIZONTAL
pages, yomitoku for VERTICAL pages.

Mirrors ocr/apple_vision.py's HORIZONTAL/VERTICAL engine split: Windows.Media.Ocr
(winocr) is Microsoft's built-in OCR, analogous to Apple's default Vision
framework, and -- like Vision -- is assumed unable to recognize vertical
Japanese prose in natural reading order (実機検証対象: not yet confirmed
against a real vertical Kindle page, but assumed by analogy with the
documented Vision limitation that motivated apple_vision.py's own
HORIZONTAL/VERTICAL split). yomitoku, a Japanese-document-specialized OCR
model, is dispatched for VERTICAL instead -- the same shape as LiveText's
role on macOS, at the cost of a heavy optional torch dependency (see
pyproject.toml's `vertical-win` extra).

API shapes for both backends were pinned by direct inspection rather than
guesswork:
- winocr==0.0.15 (installed on this machine): `recognize_pil_sync(img, lang)`
  returns a "picklified" nested dict (via winocr's own `picklify()` helper,
  which recursively converts the WinRT OcrResult object graph into plain
  dicts/lists): {"text", "text_angle", "lines": [{"text", "words":
  [{"text", "bounding_rect": {"x","y","width","height"}}]}]}. Confirmed with
  a real recognize call against a synthetic image on this machine. When the
  requested language's OCR pack is not installed, winocr raises a plain
  `AssertionError` -- and its own message is a *hardcoded* "install en-US"
  suggestion regardless of which language was actually requested (verified
  empirically: `recognize_bytes`'s `assert .... is_language_supported(...),
  cmd` uses a string literal for `cmd`, not an f-string), so this module
  does not relay that message and instead names the actually-requested
  language.
- yomitoku==0.13.0: `from yomitoku import OCR`; `OCR(device=..., configs=...)`
  -- note the constructor's own default device is "cuda", which would fail
  outright on this CPU-only Windows deployment, so device must be passed
  explicitly; `configs={"text_recognizer": {"model_name": ...}}` selects the
  text_recognizer weights (see _VERTICAL_RECOGNIZER_MODELS -- WindowsOcrEngine's
  vertical_model_name, in turn driven by the CLI's --ocr-quality, controls
  this). `analyzer(bgr_ndarray)` returns `(OCRSchema, vis)`, where
  `OCRSchema.words: list[WordPrediction]` and each WordPrediction has
  `.points` (4 [x, y] int pairs, a quad), `.content` (str), and `.rec_score`
  (float). This shape was confirmed by reading yomitoku's pinned GitHub
  source (schemas/document_analyzer.py, ocr.py) and by real recognition
  runs against actual vertical Kindle pages (see _VERTICAL_RECOGNIZER_MODELS'
  benchmark comment).
"""

from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect
from kindle2pdf.ocr.base import OcrEngine
from kindle2pdf.ocr.reading_order import sort_reading_order

_DEFAULT_LANGUAGE = "ja"

# yomitoku text_recognizer model choices for VERTICAL pages, selected by
# --ocr-quality via WindowsOcrEngine's vertical_model_name.
#
# Benchmarked 2026-07-13 on this machine against a real Kindle vertical body
# page (1441x984, CPU torch 2.13.0+cpu, 12 logical cores):
# - "parseq-large-v4_1" (yomitoku's own default): TextRecognizer ~40s/page
#   (TextDetector ~3s) -- too slow for large books on CPU-only hardware.
# - "parseq-small": TextRecognizer ~2s/page (~5s/page total), ~8x faster.
#   Accuracy on a dense 34-line body page was comparable to parseq-large-v4_1
#   overall, though the two models err on different lines (parseq-small got
#   39歳/6000万人/蛮族/ピウス right where parseq-large-v4_1 was wrong, and
#   vice versa for 五賢帝/瞑想/軍隊) -- neither is uniformly more accurate.
# - "parseq-tiny" (yomitoku's official --lite recognizer) was REJECTED:
#   its max_label_length=50 truncates the long (~60-char) lines common in
#   vertical Kindle prose, catastrophically dropping content.
# - Converting text_detector to ONNX (infer_onnx=True) was also REJECTED:
#   on this torch/onnx stack, torch.onnx's version_converter raises
#   "No Adapter To Version 17 for Resize" (plus a separate cp932
#   UnicodeEncodeError from torch's verbose print unless PYTHONUTF8=1).
_VERTICAL_RECOGNIZER_MODELS = {
    "speed": "parseq-small",
    "accuracy": "parseq-large-v4_1",
}

# Module-level yomitoku analyzer instances, created lazily on first VERTICAL
# recognize() call and cached per model_name (not a single slot): switching
# --ocr-quality mid-process must not silently keep returning the
# first-loaded model. Constructing OCR() loads ONNX detector/recognizer
# weights (downloaded from the HF hub on first use) -- expensive versus a
# single inference call -- so each model is loaded at most once per process
# and reused across every vertical page in a run, mirroring
# screen_capturer_win.py's mss.MSS() instance caching for the same reason.
_yomitoku_analyzers: dict = {}


def winocr_lines_to_words(
    raw: list[tuple[str, tuple[int, int, int, int]]],
) -> list[OcrWord]:
    """Convert winocr's raw (text, (x, y, w, h)) tuples into OcrWords.

    Args:
        raw: (text, bbox) tuples, bbox already px/top-left-origin (no
            y-flip needed -- unlike Vision's normalized bottom-left-origin
            bboxes, Windows.Media.Ocr reports pixel rects directly).

    Returns:
        OcrWords with confidence fixed at 1.0 (Windows.Media.Ocr exposes no
        per-word confidence score, unlike Apple Vision).
    """
    words: list[OcrWord] = []
    for text, (x, y, width, height) in raw:
        words.append(
            OcrWord(
                text=text,
                # Clamped to a minimum of 1px for the same reason
                # normalized_to_rect clamps Apple Vision bboxes (data
                # contracts §1: a Rect must have positive extent).
                bbox=Rect(x=x, y=y, width=max(1, width), height=max(1, height)),
                confidence=1.0,
            )
        )
    return words


def yomitoku_items_to_words(
    items: list[tuple[str, list[tuple[int, int]], float]],
) -> list[OcrWord]:
    """Convert yomitoku's raw (content, quad, rec_score) tuples into OcrWords.

    yomitoku reports each word's bounding box as a quadrilateral (4 corner
    points, since scanned documents can have rotated/skewed text), but
    kindle2pdf's Rect is axis-aligned. Kindle page renders are not rotated,
    so collapsing the quad to its axis-aligned bounding box (min/max over
    the 4 points) loses no real information for this use case.

    Args:
        items: (content, quad, rec_score) tuples. quad is 4 (x, y) int
            pairs in image px, top-left origin (no y-flip needed).

    Returns:
        OcrWords with axis-aligned Rect bboxes and confidence=rec_score.
    """
    words: list[OcrWord] = []
    for content, quad, rec_score in items:
        xs = [x for x, _y in quad]
        ys = [y for _x, y in quad]
        x_min, x_max = min(xs), max(xs)
        y_min, y_max = min(ys), max(ys)
        words.append(
            OcrWord(
                text=content,
                bbox=Rect(
                    x=x_min,
                    y=y_min,
                    # Clamped to a minimum of 1px, matching the same
                    # data-contract §1 guarantee winocr_lines_to_words (and
                    # apple_vision's normalized_to_rect) enforce.
                    width=max(1, x_max - x_min),
                    height=max(1, y_max - y_min),
                ),
                confidence=rec_score,
            )
        )
    return words


def _recognize_winocr_raw(
    image: Image.Image, language: str
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Run winocr (Windows.Media.Ocr) and return flattened per-word raw data.

    Isolated as a module-level function (rather than inlined in
    WindowsOcrEngine.recognize) so tests can monkeypatch it and avoid
    invoking real OCR / importing winocr at module import time.

    Args:
        image: PIL Image to recognize.
        language: BCP-47-ish language tag (e.g. "ja", "en"), passed straight
            through to winocr.

    Returns:
        List of (text, (x, y, width, height)) tuples, one per recognized
        word, flattened across every recognized line.

    Raises:
        RuntimeError: If the requested language's Windows OCR pack is not
            installed (winocr raises a plain AssertionError for this; see
            module docstring for why that message is not relayed as-is).
    """
    import winocr

    try:
        result = winocr.recognize_pil_sync(image, language)
    except AssertionError as e:
        raise RuntimeError(
            f"Windows OCR の言語パック（{language}）が利用できません。"
            "管理者権限のPowerShellで次を実行してください: "
            f'Add-WindowsCapability -Online -Name "Language.OCR~~~{language}-JP~0.0.1.0"'
            "（英語ページの場合は Language.OCR~~~en-US~0.0.1.0）。"
        ) from e

    words: list[tuple[str, tuple[int, int, int, int]]] = []
    for line in result["lines"]:
        for word in line["words"]:
            rect = word["bounding_rect"]
            words.append(
                (
                    word["text"],
                    (int(rect["x"]), int(rect["y"]), int(rect["width"]), int(rect["height"])),
                )
            )
    return words


def _recognize_yomitoku_raw(
    image: Image.Image, model_name: str
) -> list[tuple[str, list[tuple[int, int]], float]]:
    """Run yomitoku and return raw per-word (content, quad, rec_score) data.

    Isolated as a module-level function (rather than inlined in
    WindowsOcrEngine.recognize) so tests can monkeypatch it and avoid
    invoking real OCR / importing yomitoku at module import time (yomitoku
    is an optional, torch-heavy dependency; see pyproject.toml's
    `vertical-win` extra).

    Args:
        image: PIL Image to recognize.
        model_name: yomitoku text_recognizer model name (e.g. "parseq-small"
            or "parseq-large-v4_1"; see _VERTICAL_RECOGNIZER_MODELS).

    Returns:
        List of (content, quad, rec_score) tuples. quad is 4 (x, y) int
        pairs, image px, top-left origin.

    Raises:
        RuntimeError: If yomitoku is not installed.
    """
    try:
        import numpy as np
        from yomitoku import OCR
    except ImportError as e:
        raise RuntimeError(
            "縦書きページのOCR（yomitoku）がインストールされていません。"
            "`uv sync --extra vertical-win` を実行してください。"
        ) from e

    analyzer = _yomitoku_analyzers.get(model_name)
    if analyzer is None:
        # device="cpu" is explicit: yomitoku.OCR's own default is "cuda",
        # which would fail outright on this CPU-only Windows deployment
        # (torch's PyPI Windows wheels have no CUDA toolkit bundled/expected
        # here; see pyproject.toml's vertical-win extra notes).
        analyzer = OCR(
            configs={"text_recognizer": {"model_name": model_name}}, device="cpu"
        )
        _yomitoku_analyzers[model_name] = analyzer

    # yomitoku.OCR.__call__ expects a cv2-style BGR numpy array (confirmed
    # against yomitoku's ocr.py source: "img (np.ndarray): cv2 image(BGR)"),
    # not a PIL Image.
    rgb_array = np.array(image.convert("RGB"))
    bgr_array = rgb_array[:, :, ::-1]

    results, _vis = analyzer(bgr_array)

    return [
        (word.content, [(int(x), int(y)) for x, y in word.points], word.rec_score)
        for word in results.words
    ]


class WindowsOcrEngine(OcrEngine):
    """OCR engine backed by winocr (HORIZONTAL) and yomitoku (VERTICAL)."""

    def __init__(
        self,
        language: str = _DEFAULT_LANGUAGE,
        vertical_model_name: str = _VERTICAL_RECOGNIZER_MODELS["speed"],
    ) -> None:
        """Initialize the engine.

        Args:
            language: winocr language tag used for HORIZONTAL pages.
                Defaults to Japanese. Not used for VERTICAL pages (yomitoku
                is Japanese-specialized and takes no language parameter).
            vertical_model_name: yomitoku text_recognizer model name used for
                VERTICAL pages. Defaults to "parseq-small" (the "speed"
                choice in _VERTICAL_RECOGNIZER_MODELS, ~5s/page total vs.
                ~40s/page for the old "accuracy" default) -- see that
                mapping's comment for the benchmark backing this default.
        """
        self.language = language
        self.vertical_model_name = vertical_model_name

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        """Recognize text in an image using winocr or yomitoku, in reading order.

        Args:
            image: PIL Image object to perform OCR on.
            mode: Page orientation mode (VERTICAL or HORIZONTAL), selecting
                the OCR backend.

        Returns:
            OcrResult containing recognized words with px bboxes, sorted
            into natural reading order for the given mode.
        """
        if mode == PageMode.VERTICAL:
            raw_items = _recognize_yomitoku_raw(image, self.vertical_model_name)
            words = yomitoku_items_to_words(raw_items)
        else:
            raw_words = _recognize_winocr_raw(image, self.language)
            words = winocr_lines_to_words(raw_words)

        return OcrResult(words=sort_reading_order(words, mode))
