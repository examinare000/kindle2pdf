"""Test cases for Calibrator region validation and persistence."""

import pytest

from kindle2pdf.models import ScreenRegion
from kindle2pdf.config_store import ConfigStore
from kindle2pdf.calibrator import Calibrator, InvalidRegionError


class TestInvalidRegionError:
    """Test InvalidRegionError exception."""

    def test_is_value_error(self):
        """InvalidRegionError should be a subclass of ValueError."""
        error = InvalidRegionError("test")
        assert isinstance(error, ValueError)


class TestCalibratorValidation:
    """Test region validation in calibrator."""

    def test_calibrate_valid_region_saves_to_store(self, tmp_path):
        """Valid region should be saved to store."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=300, height=400)

        calibrator.calibrate(region, display=1)

        loaded_region, loaded_display = store.load_calibration()
        assert loaded_region == region
        assert loaded_display == 1

    def test_calibrate_zero_width_raises_invalid_region_error(self, tmp_path):
        """Region with width=0 should raise InvalidRegionError."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=0, height=400)

        with pytest.raises(InvalidRegionError):
            calibrator.calibrate(region)

        # Verify nothing was saved
        assert store.load_calibration() is None

    def test_calibrate_negative_width_raises_invalid_region_error(self, tmp_path):
        """Region with negative width should raise InvalidRegionError."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=-10, height=400)

        with pytest.raises(InvalidRegionError):
            calibrator.calibrate(region)

        # Verify nothing was saved
        assert store.load_calibration() is None

    def test_calibrate_zero_height_raises_invalid_region_error(self, tmp_path):
        """Region with height=0 should raise InvalidRegionError."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=300, height=0)

        with pytest.raises(InvalidRegionError):
            calibrator.calibrate(region)

        # Verify nothing was saved
        assert store.load_calibration() is None

    def test_calibrate_negative_height_raises_invalid_region_error(self, tmp_path):
        """Region with negative height should raise InvalidRegionError."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=300, height=-50)

        with pytest.raises(InvalidRegionError):
            calibrator.calibrate(region)

        # Verify nothing was saved
        assert store.load_calibration() is None

    def test_calibrate_both_dimensions_zero_raises_invalid_region_error(self, tmp_path):
        """Region with width=0 and height=0 should raise InvalidRegionError."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=0, height=0)

        with pytest.raises(InvalidRegionError):
            calibrator.calibrate(region)

        # Verify nothing was saved
        assert store.load_calibration() is None

    def test_calibrate_default_display_is_zero(self, tmp_path):
        """Default display parameter should be 0."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=100, y=200, width=300, height=400)

        calibrator.calibrate(region)

        loaded_region, loaded_display = store.load_calibration()
        assert loaded_display == 0

    def test_calibrate_custom_display(self, tmp_path):
        """Custom display ID should be saved correctly."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)
        region = ScreenRegion(x=50, y=60, width=200, height=250)
        display = 3

        calibrator.calibrate(region, display=display)

        loaded_region, loaded_display = store.load_calibration()
        assert loaded_display == display

    def test_calibrate_replaces_previous_calibration(self, tmp_path):
        """New calibration should replace previous one."""
        store = ConfigStore(tmp_path / "config.json")
        calibrator = Calibrator(store)

        # First calibration
        region1 = ScreenRegion(x=100, y=200, width=300, height=400)
        calibrator.calibrate(region1, display=1)

        # Second calibration
        region2 = ScreenRegion(x=10, y=20, width=30, height=40)
        calibrator.calibrate(region2, display=2)

        # Should load the second one
        loaded_region, loaded_display = store.load_calibration()
        assert loaded_region == region2
        assert loaded_display == 2
