"""Tests for kindle2pdf domain models."""

import pytest
from kindle2pdf.models import (
    PageMode,
    TurnMethod,
    TurnDirection,
    ScreenRegion,
    Rect,
    OcrWord,
    OcrResult,
    OptimizeConfig,
    RunConfig,
)


# Enum tests
class TestPageMode:
    def test_page_mode_vertical(self) -> None:
        """Test PageMode.VERTICAL has value 'vertical'."""
        assert PageMode.VERTICAL.value == "vertical"

    def test_page_mode_horizontal(self) -> None:
        """Test PageMode.HORIZONTAL has value 'horizontal'."""
        assert PageMode.HORIZONTAL.value == "horizontal"


class TestTurnMethod:
    def test_turn_method_key(self) -> None:
        """Test TurnMethod.KEY has value 'key'."""
        assert TurnMethod.KEY.value == "key"

    def test_turn_method_click(self) -> None:
        """Test TurnMethod.CLICK has value 'click'."""
        assert TurnMethod.CLICK.value == "click"


class TestTurnDirection:
    def test_turn_direction_next(self) -> None:
        """Test TurnDirection.NEXT has value 'next'."""
        assert TurnDirection.NEXT.value == "next"

    def test_turn_direction_prev(self) -> None:
        """Test TurnDirection.PREV has value 'prev'."""
        assert TurnDirection.PREV.value == "prev"


# Geometry tests
class TestScreenRegion:
    def test_screen_region_creation(self) -> None:
        """Test ScreenRegion can be created with x, y, width, height."""
        region = ScreenRegion(x=100, y=50, width=800, height=1200)
        assert region.x == 100
        assert region.y == 50
        assert region.width == 800
        assert region.height == 1200

    def test_screen_region_is_frozen(self) -> None:
        """Test ScreenRegion is immutable (frozen)."""
        region = ScreenRegion(x=100, y=50, width=800, height=1200)
        with pytest.raises(AttributeError):
            region.x = 200


class TestRect:
    def test_rect_creation(self) -> None:
        """Test Rect can be created with x, y, width, height."""
        rect = Rect(x=10, y=20, width=300, height=400)
        assert rect.x == 10
        assert rect.y == 20
        assert rect.width == 300
        assert rect.height == 400

    def test_rect_is_frozen(self) -> None:
        """Test Rect is immutable (frozen)."""
        rect = Rect(x=10, y=20, width=300, height=400)
        with pytest.raises(AttributeError):
            rect.x = 50

    def test_screen_region_and_rect_are_distinct_types(self) -> None:
        """Test ScreenRegion and Rect are separate types to prevent unit confusion."""
        region = ScreenRegion(x=100, y=50, width=800, height=1200)
        rect = Rect(x=100, y=50, width=800, height=1200)
        assert not isinstance(region, Rect)
        assert not isinstance(rect, ScreenRegion)


# OCR models
class TestOcrWord:
    def test_ocr_word_creation(self) -> None:
        """Test OcrWord holds text, bbox, and confidence."""
        bbox = Rect(x=10, y=20, width=100, height=30)
        word = OcrWord(text="Hello", bbox=bbox, confidence=0.95)
        assert word.text == "Hello"
        assert word.bbox == bbox
        assert word.confidence == 0.95

    def test_ocr_word_is_frozen(self) -> None:
        """Test OcrWord is immutable."""
        bbox = Rect(x=10, y=20, width=100, height=30)
        word = OcrWord(text="Hello", bbox=bbox, confidence=0.95)
        with pytest.raises(AttributeError):
            word.text = "World"


class TestOcrResult:
    def test_ocr_result_creation_with_words(self) -> None:
        """Test OcrResult can be created with a list of words."""
        bbox1 = Rect(x=10, y=20, width=100, height=30)
        bbox2 = Rect(x=120, y=20, width=100, height=30)
        word1 = OcrWord(text="Hello", bbox=bbox1, confidence=0.95)
        word2 = OcrWord(text="World", bbox=bbox2, confidence=0.92)
        result = OcrResult(words=[word1, word2])
        assert len(result.words) == 2
        assert result.words[0].text == "Hello"
        assert result.words[1].text == "World"

    def test_ocr_result_default_empty_words(self) -> None:
        """Test OcrResult defaults to empty word list."""
        result = OcrResult()
        assert result.words == []

    def test_ocr_result_full_text_single_word(self) -> None:
        """Test OcrResult.full_text returns single word."""
        bbox = Rect(x=10, y=20, width=100, height=30)
        word = OcrWord(text="Hello", bbox=bbox, confidence=0.95)
        result = OcrResult(words=[word])
        assert result.full_text == "Hello"

    def test_ocr_result_full_text_multiple_words(self) -> None:
        """Test OcrResult.full_text joins words with newlines."""
        bbox1 = Rect(x=10, y=20, width=100, height=30)
        bbox2 = Rect(x=120, y=20, width=100, height=30)
        word1 = OcrWord(text="Hello", bbox=bbox1, confidence=0.95)
        word2 = OcrWord(text="World", bbox=bbox2, confidence=0.92)
        result = OcrResult(words=[word1, word2])
        assert result.full_text == "Hello\nWorld"

    def test_ocr_result_full_text_empty(self) -> None:
        """Test OcrResult.full_text is empty string when no words."""
        result = OcrResult()
        assert result.full_text == ""


# Configuration models
class TestOptimizeConfig:
    def test_optimize_config_defaults(self) -> None:
        """Test OptimizeConfig has correct defaults."""
        config = OptimizeConfig()
        assert config.enabled is False
        assert config.max_width is None
        assert config.grayscale is False
        assert config.jpeg_quality == 80

    def test_optimize_config_custom_values(self) -> None:
        """Test OptimizeConfig can be customized."""
        config = OptimizeConfig(
            enabled=True,
            max_width=1024,
            grayscale=True,
            jpeg_quality=90,
        )
        assert config.enabled is True
        assert config.max_width == 1024
        assert config.grayscale is True
        assert config.jpeg_quality == 90


class TestRunConfig:
    def test_run_config_minimal(self) -> None:
        """Test RunConfig with only required field (mode)."""
        config = RunConfig(mode=PageMode.VERTICAL)
        assert config.mode == PageMode.VERTICAL
        assert config.turn_method == TurnMethod.KEY
        assert config.turn_direction == TurnDirection.NEXT
        assert config.click_point is None
        assert config.title is None
        assert config.author is None
        assert config.output_dir == "./output"
        assert config.max_pages == 999
        assert config.stop_after == 2
        assert config.diff_threshold == 0.02
        assert config.ocr == "apple"
        assert isinstance(config.optimize, OptimizeConfig)
        assert config.optimize.enabled is False

    def test_run_config_all_fields(self) -> None:
        """Test RunConfig with all fields specified."""
        optimize = OptimizeConfig(enabled=True, max_width=1024)
        config = RunConfig(
            mode=PageMode.HORIZONTAL,
            turn_method=TurnMethod.CLICK,
            turn_direction=TurnDirection.PREV,
            click_point=(500, 300),
            title="My Book",
            author="John Doe",
            output_dir="/tmp/output",
            max_pages=500,
            stop_after=3,
            diff_threshold=0.05,
            ocr="tesseract",
            optimize=optimize,
        )
        assert config.mode == PageMode.HORIZONTAL
        assert config.turn_method == TurnMethod.CLICK
        assert config.turn_direction == TurnDirection.PREV
        assert config.click_point == (500, 300)
        assert config.title == "My Book"
        assert config.author == "John Doe"
        assert config.output_dir == "/tmp/output"
        assert config.max_pages == 500
        assert config.stop_after == 3
        assert config.diff_threshold == 0.05
        assert config.ocr == "tesseract"
        assert config.optimize.enabled is True
        assert config.optimize.max_width == 1024

    def test_run_config_optimize_default_is_independent_instance(self) -> None:
        """Test each RunConfig instance gets its own OptimizeConfig instance."""
        config1 = RunConfig(mode=PageMode.VERTICAL)
        config2 = RunConfig(mode=PageMode.HORIZONTAL)
        # They should be different instances
        assert config1.optimize is not config2.optimize
        # But both should have the default values
        assert config1.optimize.enabled is False
        assert config2.optimize.enabled is False

    def test_run_config_mode_is_required(self) -> None:
        """Test that RunConfig.mode is required (no default value)."""
        with pytest.raises(TypeError):
            RunConfig()  # type: ignore

    def test_run_config_focus_timeout_default(self) -> None:
        """Test RunConfig.focus_timeout_seconds defaults to 60.0 seconds."""
        config = RunConfig(mode=PageMode.VERTICAL)
        assert config.focus_timeout_seconds == 60.0

    def test_run_config_focus_timeout_custom(self) -> None:
        """Test RunConfig.focus_timeout_seconds can be customized."""
        config = RunConfig(mode=PageMode.VERTICAL, focus_timeout_seconds=30.0)
        assert config.focus_timeout_seconds == 30.0
