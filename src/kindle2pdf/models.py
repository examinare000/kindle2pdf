"""Domain models for kindle2pdf."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# Enums
class PageMode(str, Enum):
    """Page orientation mode."""

    VERTICAL = "vertical"
    HORIZONTAL = "horizontal"


class TurnMethod(str, Enum):
    """Method for turning the page."""

    KEY = "key"
    CLICK = "click"


class TurnDirection(str, Enum):
    """Direction of page turn."""

    NEXT = "next"
    PREV = "prev"


# Geometry models (immutable)
@dataclass(frozen=True)
class ScreenRegion:
    """Screen region in points (pt), global coordinates, top-left origin.

    Used for calibration region, capture area, and click coordinates.
    """

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Rect:
    """Rectangle in pixels (px), top-left origin.

    Used for OCR bboxes and internal geometry.
    """

    x: int
    y: int
    width: int
    height: int


# OCR models
@dataclass(frozen=True)
class OcrWord:
    """A recognized word from OCR."""

    text: str
    bbox: Rect
    confidence: float


@dataclass
class OcrResult:
    """OCR recognition result."""

    words: list[OcrWord] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        """Join all word texts with newlines.

        Returns:
            Full text or empty string if no words.
        """
        return "\n".join(word.text for word in self.words)


# Configuration models
@dataclass
class OptimizeConfig:
    """Image optimization configuration."""

    enabled: bool = False
    max_width: Optional[int] = None
    grayscale: bool = False
    jpeg_quality: int = 80


@dataclass
class RunConfig:
    """Runtime configuration for page capture and PDF generation."""

    mode: PageMode
    turn_method: TurnMethod = TurnMethod.KEY
    turn_direction: TurnDirection = TurnDirection.NEXT
    click_point: Optional[tuple[int, int]] = None
    title: Optional[str] = None
    author: Optional[str] = None
    output_dir: str = "./output"
    max_pages: int = 999
    stop_after: int = 2
    diff_threshold: float = 0.02
    ocr: str = "apple"
    optimize: OptimizeConfig = field(default_factory=OptimizeConfig)
    focus_timeout_seconds: float = 60.0
    # 書籍末尾の奥付ページをスキャン後に破棄するか（既定で破棄）。奥付は本文で
    # はなく読了後は不要なため、自然終了（end-of-book 検出）到達時のみ最終
    # ページを1枚破棄する。max_pages 打ち切りでは奥付未到達のため対象外。
    drop_last_page: bool = True
