"""Tests for screen_capturer: screencapture command building and PIL Image capture.

The real macOS `screencapture` invocation is an OS-level boundary that is not
exercised here (no real screenshot is taken). Instead:
- `build_screencapture_command` is a pure function tested directly.
- `ScreenCapturer.capture` has `subprocess.run` monkeypatched with a fake
  that materializes a PNG at the requested output path, mirroring what the
  real `screencapture` binary does as a side effect.
"""

import subprocess
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from kindle2pdf.models import ScreenRegion
from kindle2pdf.screen_capturer import ScreenCapturer, build_screencapture_command


class TestBuildScreencaptureCommand:
    """Tests for build_screencapture_command pure function."""

    def test_command_structure(self):
        """Command includes silent flag, png format, region spec, and output path."""
        region = ScreenRegion(x=100, y=50, width=800, height=1200)
        command = build_screencapture_command(region, "/tmp/out.png")

        assert command == [
            "screencapture",
            "-x",
            "-t",
            "png",
            "-R100,50,800,1200",
            "/tmp/out.png",
        ]

    def test_region_spec_uses_global_coordinates(self):
        """-R spec reflects negative/global coordinates for sub-displays as-is."""
        region = ScreenRegion(x=-500, y=20, width=640, height=480)
        command = build_screencapture_command(region, "/tmp/sub.png")

        assert "-R-500,20,640,480" in command

    def test_output_path_is_last_argument(self):
        """The output path is passed as the final positional argument."""
        region = ScreenRegion(x=0, y=0, width=100, height=100)
        command = build_screencapture_command(region, "/tmp/foo/bar.png")

        assert command[-1] == "/tmp/foo/bar.png"


class TestScreenCapturerCapture:
    """Tests for ScreenCapturer.capture using a mocked subprocess.run."""

    @staticmethod
    def _fake_run_writes_png(size=(80, 60), color=(10, 20, 30)):
        """Build a subprocess.run replacement that materializes a PNG at the output path.

        Mirrors what real `screencapture` does (produce a file at the given
        path) without invoking the OS-level screenshot boundary.
        """

        def _fake_run(command, check=False):
            output_path = Path(command[-1])
            Image.new("RGB", size, color).save(output_path, format="PNG")
            return subprocess.CompletedProcess(command, 0)

        return _fake_run

    def test_capture_returns_pil_image_of_expected_size(self, tmp_path, monkeypatch):
        """capture() opens the file screencapture produced and returns a PIL Image."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.subprocess.run",
            self._fake_run_writes_png(size=(80, 60)),
        )
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=0, y=0, width=80, height=60)

        image = capturer.capture(region)

        assert isinstance(image, Image.Image)
        assert image.size == (80, 60)

    def test_capture_invokes_subprocess_with_check_true(self, tmp_path, monkeypatch):
        """capture() runs the built command with check=True so failures raise."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            output_path = Path(command[-1])
            Image.new("RGB", (10, 10)).save(output_path, format="PNG")
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr("kindle2pdf.screen_capturer.subprocess.run", _recording_run)
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=10, y=20, width=300, height=400)

        capturer.capture(region)

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command[0] == "screencapture"
        assert "-R10,20,300,400" in command

    def test_capture_uses_tmp_dir_for_output_path(self, tmp_path, monkeypatch):
        """The output path passed to screencapture lives under the configured tmp_dir."""
        seen_paths = []

        def _fake_run(command, check=False):
            output_path = Path(command[-1])
            seen_paths.append(output_path)
            Image.new("RGB", (10, 10)).save(output_path, format="PNG")
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr("kindle2pdf.screen_capturer.subprocess.run", _fake_run)
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        capturer.capture(region)

        assert len(seen_paths) == 1
        assert seen_paths[0].parent == tmp_path

    def test_capture_cleans_up_temp_file_after_returning(self, tmp_path, monkeypatch):
        """After capture() returns, the intermediate PNG is removed from tmp_dir."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.subprocess.run",
            self._fake_run_writes_png(),
        )
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=0, y=0, width=80, height=60)

        capturer.capture(region)

        # No leftover PNG files should remain in tmp_dir after capture.
        assert list(tmp_path.glob("*.png")) == []

    def test_capture_image_data_is_loaded_into_memory(self, tmp_path, monkeypatch):
        """The returned Image can be used after the backing temp file is deleted.

        This confirms .load() was called (not lazy) - capture() removes the
        temp file before returning, so a lazily-loaded Image would raise.
        """
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.subprocess.run",
            self._fake_run_writes_png(size=(20, 20), color=(200, 0, 0)),
        )
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=0, y=0, width=20, height=20)

        image = capturer.capture(region)

        # Accessing pixel data would fail if the file were gone and image
        # were still lazily backed by it.
        assert image.getpixel((0, 0)) == (200, 0, 0)

    def test_capture_raises_when_screencapture_fails(self, tmp_path, monkeypatch):
        """A non-zero screencapture exit propagates as CalledProcessError."""

        def _failing_run(command, check=False):
            raise subprocess.CalledProcessError(returncode=1, cmd=command)

        monkeypatch.setattr("kindle2pdf.screen_capturer.subprocess.run", _failing_run)
        capturer = ScreenCapturer(tmp_dir=tmp_path)
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        with pytest.raises(subprocess.CalledProcessError):
            capturer.capture(region)


class TestScreenCapturerDefaultTmpDir:
    """Tests for ScreenCapturer default tmp_dir behavior."""

    def test_default_tmp_dir_is_system_tempdir(self):
        """Without an explicit tmp_dir, ScreenCapturer falls back to the system temp dir."""
        capturer = ScreenCapturer()
        assert capturer._tmp_dir == Path(tempfile.gettempdir())
