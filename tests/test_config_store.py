"""Test cases for ConfigStore persistence."""

import json
import os
import pytest

from kindle2pdf.models import ScreenRegion
from kindle2pdf.config_store import ConfigStore


class TestConfigStore:
    """Test cases for ConfigStore persistence."""

    def test_save_and_load_roundtrip(self, tmp_path):
        """Calibration region and display should match after save-load."""
        store = ConfigStore(tmp_path / "config.json")
        region = ScreenRegion(x=100, y=200, width=300, height=400)
        display = 1

        store.save_calibration(region, display)
        loaded_region, loaded_display = store.load_calibration()

        assert loaded_region == region
        assert loaded_display == display

    def test_load_returns_none_when_file_missing(self, tmp_path):
        """load_calibration() should return None if file does not exist."""
        store = ConfigStore(tmp_path / "config.json")
        result = store.load_calibration()
        assert result is None

    def test_save_creates_parent_directory(self, tmp_path):
        """save_calibration should create parent directories if missing."""
        store = ConfigStore(tmp_path / "subdir" / "config.json")
        region = ScreenRegion(x=10, y=20, width=30, height=40)

        store.save_calibration(region, 0)

        assert (tmp_path / "subdir" / "config.json").exists()

    def test_no_temp_file_left_after_successful_save(self, tmp_path):
        """Cleanup after successful save: no temp file should remain."""
        config_path = tmp_path / "config.json"
        store = ConfigStore(config_path)
        region = ScreenRegion(x=50, y=60, width=70, height=80)

        store.save_calibration(region, 0)

        # Only the main file should exist, no temp files
        all_files = list(tmp_path.glob("*"))
        assert len(all_files) == 1
        assert all_files[0].name == "config.json"

    def test_atomic_write_preserves_existing_file_on_replace_failure(
        self, tmp_path, monkeypatch
    ):
        """True atomicity: os.replace failure should not corrupt existing file."""
        config_path = tmp_path / "config.json"
        store = ConfigStore(config_path)

        # Save initial calibration
        region1 = ScreenRegion(x=10, y=20, width=30, height=40)
        store.save_calibration(region1, 1)

        # Read back to verify
        loaded_region, loaded_display = store.load_calibration()
        assert loaded_region == region1
        assert loaded_display == 1

        # Mock os.replace to fail
        original_replace = os.replace

        def failing_replace(src, dst):
            raise OSError("Simulated replace failure")

        monkeypatch.setattr(os, "replace", failing_replace)

        # Try to save new calibration; should fail
        region2 = ScreenRegion(x=100, y=200, width=300, height=400)
        with pytest.raises(OSError):
            store.save_calibration(region2, 2)

        # Restore os.replace to check original file is intact
        monkeypatch.setattr(os, "replace", original_replace)

        # Original file should be unchanged
        loaded_region_after, loaded_display_after = store.load_calibration()
        assert loaded_region_after == region1
        assert loaded_display_after == 1

    def test_save_writes_correct_json_structure(self, tmp_path):
        """JSON should have correct structure with region and display keys."""
        config_path = tmp_path / "config.json"
        store = ConfigStore(config_path)
        region = ScreenRegion(x=100, y=200, width=300, height=400)
        display = 2

        store.save_calibration(region, display)

        with open(config_path, "r") as f:
            data = json.load(f)

        assert data["region"]["x"] == 100
        assert data["region"]["y"] == 200
        assert data["region"]["width"] == 300
        assert data["region"]["height"] == 400
        assert data["display"] == 2

    def test_load_with_corrupted_json_propagates_error(self, tmp_path):
        """load_calibration should not suppress JSON decode errors."""
        config_path = tmp_path / "config.json"
        config_path.write_text("{ invalid json }")
        store = ConfigStore(config_path)

        with pytest.raises(json.JSONDecodeError):
            store.load_calibration()

    def test_temporary_file_cleaned_up_on_json_dump_failure(
        self, tmp_path, monkeypatch
    ):
        """Failure cleanup: temp file should be deleted if json.dump fails."""
        config_path = tmp_path / "config.json"
        store = ConfigStore(config_path)
        region = ScreenRegion(x=100, y=200, width=300, height=400)

        # Mock json.dump to fail
        original_dump = json.dump

        def failing_dump(obj, fp, **kwargs):
            raise ValueError("Simulated json.dump failure")

        monkeypatch.setattr(json, "dump", failing_dump)

        # Try to save; should fail
        with pytest.raises(ValueError):
            store.save_calibration(region, 0)

        # Restore json.dump
        monkeypatch.setattr(json, "dump", original_dump)

        # No temp files should remain in directory
        all_files = list(tmp_path.glob("*"))
        tmp_files = [f for f in all_files if f.suffix == ".tmp"]
        assert len(tmp_files) == 0
