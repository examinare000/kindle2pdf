"""Abstract base class and fake implementation for OCR engines."""

from abc import ABC, abstractmethod

from PIL import Image

from kindle2pdf.models import OcrResult, PageMode


class OcrEngine(ABC):
    """Abstract base class for OCR engines.

    Defines the interface that all OCR implementations must follow.
    """

    @abstractmethod
    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        """Recognize text in an image using OCR.

        Performs optical character recognition on the provided image and returns
        a structured result containing recognized words with their bounding boxes
        (in pixels) and confidence scores.

        Args:
            image: PIL Image object to perform OCR on.
            mode: Page orientation mode (VERTICAL or HORIZONTAL).

        Returns:
            OcrResult containing recognized words with bboxes and confidence scores.
        """
        pass


class FakeOcrEngine(OcrEngine):
    """Fake OCR engine for testing.

    Returns a pre-scripted OcrResult regardless of input image or mode.
    Useful for unit tests that need consistent, controlled OCR output.
    """

    def __init__(self, result: OcrResult) -> None:
        """Initialize fake OCR engine with a scripted result.

        Args:
            result: The OcrResult to return from recognize() calls.
        """
        self._result = result

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        """Return the scripted result, ignoring image and mode parameters.

        Args:
            image: Ignored.
            mode: Ignored.

        Returns:
            The OcrResult provided in the constructor.
        """
        return self._result
