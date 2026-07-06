"""Apple Vision (ocrmac) OCR engine adapter."""

from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect
from kindle2pdf.ocr.base import OcrEngine

# Words are grouped into the same reading-order column when their bbox x
# coordinates (in px) differ by no more than this tolerance. Kindle page
# text rarely aligns to a single pixel column, so a small tolerance absorbs
# per-character jitter from the recognizer without merging distinct columns.
_COLUMN_TOLERANCE_PX = 30

_DEFAULT_LANGUAGES = ["ja-JP", "en-US"]


def normalized_to_rect(bbox: tuple[float, float, float, float], img_width: int, img_height: int) -> Rect:
    """Convert a Vision-style normalized bbox to a pixel Rect with top-left origin.

    Vision reports bboxes as (x, y, w, h) normalized to 0..1 with the origin
    at the bottom-left of the image. The rest of kindle2pdf works in pixels
    with a top-left origin, so the y axis must be flipped.

    Args:
        bbox: (x, y, w, h) normalized to 0..1, origin at bottom-left.
        img_width: Image width in pixels.
        img_height: Image height in pixels.

    Returns:
        Rect in pixels with top-left origin.
    """
    x, y, w, h = bbox
    # round() rather than int(): float multiplication/subtraction on the
    # normalized inputs (e.g. 1.0 - 0.8 - 0.1) accumulates binary-fraction
    # error, landing just under the intended integer (9.999999999999998
    # instead of 10). Truncating with int() would silently lose a pixel;
    # rounding recovers the intended value.
    x_px = round(x * img_width)
    width_px = max(1, round(w * img_width))
    height_px = max(1, round(h * img_height))
    y_px = round((1.0 - y - h) * img_height)
    return Rect(x=x_px, y=y_px, width=width_px, height=height_px)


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


def _recognize_raw(
    image: Image.Image, languages: list[str], mode: PageMode
) -> list[tuple[str, float, tuple]]:
    """Run ocrmac's OCR backend, chosen by page mode, and return its raw results.

    Isolated as a module-level function (rather than inlined in
    AppleVisionEngine.recognize) so tests can monkeypatch it and avoid
    invoking real OCR / importing ocrmac at module import time.

    Apple's Vision framework (the default backend, used for HORIZONTAL)
    cannot recognize vertical Japanese prose and returns zero words
    (observed empirically against real Kindle vertical pages). LiveText,
    selected via framework="livetext" with unit="line", correctly
    recognizes each vertical column as one line, so VERTICAL mode is
    dispatched there instead. On macOS versions without LiveText support
    (pre-Sonoma), ocrmac raises ImportError for this path; that error is
    allowed to propagate rather than silently falling back to vision,
    since a silent fallback would produce an empty PDF for vertical books
    without any indication of why.

    Args:
        image: PIL Image to recognize.
        languages: Vision language preference codes, e.g. ["ja-JP", "en-US"].
        mode: Page orientation mode (VERTICAL or HORIZONTAL), selecting the
            OCR backend/framework.

    Returns:
        List of (text, confidence, bbox) tuples, bbox normalized 0..1 with
        bottom-left origin.
    """
    from ocrmac import ocrmac

    if mode == PageMode.VERTICAL:
        return ocrmac.OCR(
            image,
            framework="livetext",
            language_preference=languages,
            unit="line",
        ).recognize()

    return ocrmac.OCR(image, language_preference=languages).recognize()


class AppleVisionEngine(OcrEngine):
    """OCR engine backed by Apple's Vision framework via ocrmac."""

    def __init__(self, languages: list[str] | None = None) -> None:
        """Initialize the engine.

        Args:
            languages: Vision language preference codes, in priority order.
                Defaults to Japanese then English.
        """
        self.languages = languages if languages is not None else list(_DEFAULT_LANGUAGES)

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        """Recognize text in an image using Apple Vision, in reading order.

        Args:
            image: PIL Image object to perform OCR on.
            mode: Page orientation mode (VERTICAL or HORIZONTAL).

        Returns:
            OcrResult containing recognized words with px bboxes, sorted
            into natural reading order for the given mode.
        """
        raw_results = _recognize_raw(image, self.languages, mode)
        img_width, img_height = image.size

        words = [
            OcrWord(
                text=text,
                bbox=normalized_to_rect(bbox, img_width, img_height),
                confidence=confidence,
            )
            for text, confidence, bbox in raw_results
        ]

        return OcrResult(words=sort_reading_order(words, mode))
