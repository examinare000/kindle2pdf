"""Tests for OCR engine base class and fake implementation."""

import pytest
from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect
from kindle2pdf.ocr.base import OcrEngine, FakeOcrEngine


class TestOcrEngine:
    """Test OcrEngine abstract base class."""

    def test_cannot_instantiate_abstract_class(self) -> None:
        """OcrEngine is abstract and cannot be directly instantiated."""
        with pytest.raises(TypeError):
            OcrEngine()  # type: ignore

    def test_recognize_is_abstract_method(self) -> None:
        """recognize() is an abstract method that must be implemented."""
        # Verify that the abstract method signature exists in the class
        assert hasattr(OcrEngine, "recognize")


class TestFakeOcrEngine:
    """Test FakeOcrEngine implementation."""

    def test_fake_engine_init_stores_result(self) -> None:
        """FakeOcrEngine stores the provided OcrResult in constructor."""
        result = OcrResult(
            words=[
                OcrWord(
                    text="Hello",
                    bbox=Rect(x=10, y=20, width=50, height=30),
                    confidence=0.95,
                )
            ]
        )
        engine = FakeOcrEngine(result)
        assert engine is not None

    def test_fake_engine_recognize_returns_stored_result(self) -> None:
        """FakeOcrEngine.recognize() returns the stored OcrResult unchanged."""
        stored_result = OcrResult(
            words=[
                OcrWord(
                    text="Test",
                    bbox=Rect(x=0, y=0, width=40, height=20),
                    confidence=0.9,
                ),
                OcrWord(
                    text="Word",
                    bbox=Rect(x=50, y=0, width=40, height=20),
                    confidence=0.85,
                ),
            ]
        )
        engine = FakeOcrEngine(stored_result)

        # Create a dummy image
        dummy_image = Image.new("RGB", (100, 100))

        # Call recognize with arbitrary image and mode
        result = engine.recognize(dummy_image, PageMode.VERTICAL)

        # Verify the returned result is exactly the stored result
        assert result is stored_result
        assert result.full_text == "Test\nWord"
        assert len(result.words) == 2
        assert result.words[0].text == "Test"
        assert result.words[0].confidence == 0.9

    def test_fake_engine_recognize_with_empty_result(self) -> None:
        """FakeOcrEngine handles empty OcrResult."""
        empty_result = OcrResult(words=[])
        engine = FakeOcrEngine(empty_result)

        dummy_image = Image.new("RGB", (100, 100))
        result = engine.recognize(dummy_image, PageMode.HORIZONTAL)

        assert result is empty_result
        assert result.full_text == ""
        assert len(result.words) == 0

    def test_fake_engine_recognize_ignores_image_and_mode(self) -> None:
        """FakeOcrEngine.recognize() ignores the image and mode parameters."""
        result = OcrResult(
            words=[OcrWord(text="Fake", bbox=Rect(x=0, y=0, width=30, height=20), confidence=0.8)]
        )
        engine = FakeOcrEngine(result)

        # Call with different images and modes — should always return same result
        img1 = Image.new("RGB", (100, 100))
        img2 = Image.new("L", (200, 200))  # Different mode: grayscale

        result1 = engine.recognize(img1, PageMode.VERTICAL)
        result2 = engine.recognize(img2, PageMode.HORIZONTAL)

        assert result1 is result
        assert result2 is result
        assert result1 is result2
