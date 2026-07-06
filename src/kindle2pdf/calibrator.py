"""Calibrator: Validates and persists calibration configuration."""

from .models import ScreenRegion
from .config_store import ConfigStore


class InvalidRegionError(ValueError):
    """Raised when a ScreenRegion is invalid for calibration."""

    pass


class Calibrator:
    """Validates and persists screen region calibration.

    Validates that regions have positive width and height before saving
    to persistent storage via ConfigStore.
    """

    def __init__(self, store: ConfigStore) -> None:
        """Initialize Calibrator with a ConfigStore.

        Args:
            store: ConfigStore instance for persisting calibration.
        """
        self.store = store

    def calibrate(self, region: ScreenRegion, display: int = 0) -> None:
        """Validate and persist a screen region calibration.

        Args:
            region: Screen region to calibrate (width and height must be > 0).
            display: Display ID (default 0 for primary display).

        Raises:
            InvalidRegionError: If width <= 0 or height <= 0.
        """
        if region.width <= 0 or region.height <= 0:
            raise InvalidRegionError(
                f"Invalid region: width and height must be positive, "
                f"got width={region.width}, height={region.height}"
            )

        self.store.save_calibration(region, display=display)
