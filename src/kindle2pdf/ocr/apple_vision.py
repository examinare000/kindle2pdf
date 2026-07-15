"""Apple Vision (ocrmac) OCR engine adapter."""

from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect
from kindle2pdf.ocr.base import OcrEngine

# sort_reading_order (and its tolerance constant) now live in
# ocr/reading_order.py, shared with other OCR engine backends. Re-exported
# here so existing `from kindle2pdf.ocr.apple_vision import sort_reading_order`
# imports keep working, and so this module's own recognize() can call it.
from kindle2pdf.ocr.reading_order import _COLUMN_TOLERANCE_PX, sort_reading_order  # noqa: F401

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
