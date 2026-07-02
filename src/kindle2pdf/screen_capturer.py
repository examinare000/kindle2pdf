"""Screen capture via macOS `screencapture -R`.

Wraps the OS-level screenshot boundary: `screencapture` is invoked as a
subprocess against a global-coordinate region and the resulting PNG is
loaded into a PIL Image. Command construction is a pure function so it can
be unit tested without touching the OS boundary; `capture()` is the thin,
untested-in-isolation glue around `subprocess.run`.
"""

import subprocess
import tempfile
import uuid
from pathlib import Path

from PIL import Image

from kindle2pdf.models import ScreenRegion


def build_screencapture_command(region: ScreenRegion, output_path: str) -> list[str]:
    """Build the `screencapture` command line for a region capture.

    Args:
        region: Capture area in points (pt), global coordinates (top-left
            origin). Global coordinates also address sub-displays.
        output_path: File path where `screencapture` should write the PNG.

    Returns:
        Argv list ready for subprocess.run(). `-x` suppresses the capture
        sound, `-t png` forces PNG output, `-R` selects the region as
        `x,y,width,height`.
    """
    return [
        "screencapture",
        "-x",
        "-t",
        "png",
        f"-R{region.x},{region.y},{region.width},{region.height}",
        output_path,
    ]


class ScreenCapturer:
    """Captures a screen region into a PIL Image via macOS `screencapture`."""

    def __init__(self, tmp_dir: Path | None = None) -> None:
        """Initialize ScreenCapturer.

        Args:
            tmp_dir: Directory for intermediate capture PNGs. Defaults to
                the system temp directory (e.g. /tmp) when omitted.
        """
        self._tmp_dir = Path(tmp_dir) if tmp_dir is not None else Path(tempfile.gettempdir())

    def capture(self, region: ScreenRegion) -> Image.Image:
        """Capture a screen region and return it as an in-memory PIL Image.

        IMPORTANT: the returned image's pixel dimensions do not necessarily
        match `region`'s pt dimensions. On Retina displays, `screencapture`
        renders at the display's backing scale, so px size = pt size x
        backing_scale (e.g. a 2x scale factor doubles both dimensions).
        Downstream OCR and any px->pt conversion must use the returned
        image's actual `.size`, not the input region, as the pixel basis.

        Args:
            region: Capture area in points (pt), global coordinates.

        Returns:
            PIL Image fully loaded into memory (safe to use after this
            method returns, independent of the now-deleted temp file).

        Raises:
            subprocess.CalledProcessError: If `screencapture` exits non-zero.
        """
        output_path = self._tmp_dir / f"kindle2pdf_capture_{uuid.uuid4().hex}.png"
        command = build_screencapture_command(region, str(output_path))
        subprocess.run(command, check=True)

        try:
            image = Image.open(output_path)
            image.load()
        finally:
            output_path.unlink(missing_ok=True)

        return image
