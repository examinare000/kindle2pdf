"""NDLOCR-Lite OCR engine adapter (external CLI, subprocess-based).

NDLOCR-Lite is invoked as a subprocess rather than a Python library, so
this adapter shells out to a CLI and parses its JSON output instead of
calling into an in-process recognizer like apple_vision.py does.
"""

import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect
from kindle2pdf.ocr.base import OcrEngine

# Default NDLOCR-Lite command name / executable, used by both NdlOcrEngine
# initialization and CLI verification in cli.py.
DEFAULT_NDLOCR_COMMAND = "ndlocr-lite"

# Fixed source-image filename written into the per-call temp directory.
# NDLOCR-Lite names its output JSON after the input image's stem
# (<stem>.json), so a fixed name keeps the expected output path predictable.
_SOURCE_IMAGE_FILENAME = "page.png"

_INSTALL_INSTRUCTIONS = (
    "NDLOCR-Lite が見つかりません。"
    "`uv tool install git+https://github.com/ndl-lab/ndlocr-lite` で導入してください。"
)


def _bbox_from_bounding_box(bounding_box: list[list[float]]) -> Rect:
    """Convert NDLOCR-Lite's 4-point boundingBox into a pixel Rect.

    NDLOCR-Lite reports each line's box as 4 (x, y) corner points, already
    in pixels with a top-left origin (same convention as kindle2pdf's Rect,
    so no axis flip is needed unlike apple_vision's normalized bbox). The
    point order in the documented contract is not a simple clockwise/CCW
    polygon, so rather than trust a specific index for each corner, this
    takes the min/max over all 4 points' x and y -- robust to point-order
    variance and still correct for the documented ordering.

    Args:
        bounding_box: 4 [x, y] corner points.

    Returns:
        Rect in pixels, top-left origin. Width/height are clamped to a
        minimum of 1 px (a degenerate zero-extent box would otherwise be
        possible for a single-pixel-thin detection), matching the
        positive-extent contract also enforced in apple_vision.py.
    """
    xs = [point[0] for point in bounding_box]
    ys = [point[1] for point in bounding_box]
    x_min = round(min(xs))
    y_min = round(min(ys))
    width = max(1, round(max(xs) - min(xs)))
    height = max(1, round(max(ys) - min(ys)))
    return Rect(x=x_min, y=y_min, width=width, height=height)


def _run_ndlocr_cli(command: str, image_path: Path, output_dir: Path, enable_tcy: bool) -> None:
    """Invoke the NDLOCR-Lite CLI, letting it write JSON output into output_dir.

    Isolated as a module-level function (mirroring apple_vision._recognize_raw)
    so tests can monkeypatch it and avoid invoking the real external CLI.

    Args:
        command: NDLOCR-Lite executable name or path.
        image_path: Source image to recognize.
        output_dir: Directory NDLOCR-Lite should write its <stem>.json into.
        enable_tcy: Whether to pass --enable-tcy (vertical writing improvement).

    Raises:
        FileNotFoundError: If `command` cannot be found. Not caught here --
            it propagates to NdlOcrEngine.recognize(), which translates it
            into a RuntimeError with install instructions.
        RuntimeError: If the CLI exits with a non-zero status. Includes
            stderr so the caller sees why NDLOCR-Lite failed.
    """
    args = [command, "--sourceimg", str(image_path), "--output", str(output_dir), "--json-only"]
    if enable_tcy:
        args.append("--enable-tcy")

    result = subprocess.run(args, check=False, capture_output=True, text=True)

    if result.returncode != 0:
        raise RuntimeError(
            f"NDLOCR-Lite の実行に失敗しました (exit code {result.returncode}): {result.stderr}"
        )


class NdlOcrEngine(OcrEngine):
    """OCR engine backed by the NDLOCR-Lite CLI, invoked via subprocess."""

    def __init__(self, command: str = DEFAULT_NDLOCR_COMMAND) -> None:
        """Initialize the engine.

        Args:
            command: NDLOCR-Lite executable name or path.
        """
        self.command = command

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        """Recognize text in an image using NDLOCR-Lite.

        Saves the image to a temporary directory, runs the NDLOCR-Lite CLI
        against it, and parses the resulting JSON into an OcrResult.

        Args:
            image: PIL Image object to perform OCR on.
            mode: Page orientation mode. VERTICAL passes --enable-tcy to
                improve recognition of vertical Japanese typesetting.

        Returns:
            OcrResult containing recognized words with px bboxes, in the
            reading order NDLOCR-Lite already produced (its output is
            pre-sorted via xy-cut, so no further sort is applied here --
            unlike apple_vision.py's sort_reading_order).

        Raises:
            RuntimeError: If the CLI is not installed, exits non-zero, or
                produces missing/malformed JSON output.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            image_path = tmp_path / _SOURCE_IMAGE_FILENAME
            image.save(image_path)

            try:
                _run_ndlocr_cli(
                    self.command,
                    image_path,
                    tmp_path,
                    enable_tcy=(mode == PageMode.VERTICAL),
                )
            except FileNotFoundError as e:
                raise RuntimeError(_INSTALL_INSTRUCTIONS) from e

            json_path = tmp_path / f"{image_path.stem}.json"
            if not json_path.exists():
                raise RuntimeError(f"NDLOCR-Lite の出力JSONが見つかりません: {json_path}")

            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                lines = data["contents"][0]
                words = [
                    OcrWord(
                        text=line["text"],
                        bbox=_bbox_from_bounding_box(line["boundingBox"]),
                        # NDLOCR-Lite's confidence is line-detection confidence,
                        # not character-recognition confidence -- kept as-is
                        # since OcrWord.confidence has no stricter contract.
                        confidence=line["confidence"],
                    )
                    for line in lines
                    if line["text"]
                ]
            except (json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
                raise RuntimeError(
                    f"NDLOCR-Lite の出力JSONの構造が不正です: {json_path}"
                ) from e

            return OcrResult(words=words)
