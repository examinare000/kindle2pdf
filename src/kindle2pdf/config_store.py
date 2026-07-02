"""ConfigStore: Persistence for calibration configuration."""

import json
import os
import tempfile
from pathlib import Path

from .models import ScreenRegion


class ConfigStore:
    """Manages persistent storage of calibration configuration.

    Stores calibration region and display ID as JSON with atomic writes.
    """

    def __init__(self, path: Path) -> None:
        """Initialize ConfigStore with a file path.

        Args:
            path: File path where calibration config will be persisted.
        """
        self.path = Path(path)

    def save_calibration(self, region: ScreenRegion, display: int = 0) -> None:
        """Save calibration region and display ID to file.

        Performs atomic write: write to temp file, then rename to target path
        to prevent corruption if process is interrupted mid-write.

        Args:
            region: Screen region to calibrate.
            display: Display ID (default 0 for primary display).
        """
        # Create parent directory if it doesn't exist
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # Build JSON structure
        data = {
            "region": {
                "x": region.x,
                "y": region.y,
                "width": region.width,
                "height": region.height,
            },
            "display": display,
        }

        # Atomic write: temp file then replace
        # Use same directory as target to ensure os.replace is atomic
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.path.parent,
                delete=False,
                suffix=".tmp",
            ) as tmp_file:
                tmp_path = tmp_file.name
                json.dump(data, tmp_file)

            # Atomic replace
            os.replace(tmp_path, self.path)
        except Exception:
            # Clean up temp file if write or replace fails
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def load_calibration(self) -> tuple[ScreenRegion, int] | None:
        """Load calibration region and display ID from file.

        Returns:
            Tuple of (ScreenRegion, display_id) if file exists,
            None if file does not exist.

        Raises:
            json.JSONDecodeError: If file is corrupted (propagated, not suppressed).
        """
        if not self.path.exists():
            return None

        with open(self.path, "r") as f:
            data = json.load(f)

        region = ScreenRegion(
            x=data["region"]["x"],
            y=data["region"]["y"],
            width=data["region"]["width"],
            height=data["region"]["height"],
        )
        display = data["display"]

        return region, display
