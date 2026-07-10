"""Tests for the kindle2pdf CLI (calibrate / run commands).

Pure helpers (parse_region, parse_click_point, sanitize_filename) are tested
directly. Command wiring is tested via click.testing.CliRunner, with all
OS-touching collaborators (WindowController, PdfWriter, ScreenCapturer,
AppleVisionEngine, Orchestrator, ...) patched out so no real capture/OCR/PDF
generation ever runs.
"""

import subprocess
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from kindle2pdf.calibrator import Calibrator
from kindle2pdf.cli import cli, parse_click_point, parse_region, sanitize_filename
from kindle2pdf.config_store import ConfigStore
from kindle2pdf.models import PageMode, ScreenRegion


def _save_calibration(config_path, region=None, display=0):
    """Persist a valid calibration to config_path for tests that need it."""
    store = ConfigStore(config_path)
    calibrator = Calibrator(store)
    calibrator.calibrate(
        region if region is not None else ScreenRegion(x=0, y=0, width=100, height=200),
        display=display,
    )


# ---- Pure function tests ---------------------------------------------------


class TestParseRegion:
    def test_valid_region(self):
        assert parse_region("10,20,300,400") == ScreenRegion(
            x=10, y=20, width=300, height=400
        )

    def test_wrong_element_count_raises(self):
        with pytest.raises(click.BadParameter):
            parse_region("10,20,300")

    def test_too_many_elements_raises(self):
        with pytest.raises(click.BadParameter):
            parse_region("10,20,300,400,500")

    def test_non_integer_raises(self):
        with pytest.raises(click.BadParameter):
            parse_region("a,20,300,400")

    def test_empty_string_raises(self):
        with pytest.raises(click.BadParameter):
            parse_region("")


class TestParseClickPoint:
    def test_valid_point(self):
        assert parse_click_point("100,200") == (100, 200)

    def test_wrong_element_count_raises(self):
        with pytest.raises(click.BadParameter):
            parse_click_point("100,200,300")

    def test_non_integer_raises(self):
        with pytest.raises(click.BadParameter):
            parse_click_point("x,200")

    def test_empty_string_raises(self):
        with pytest.raises(click.BadParameter):
            parse_click_point("")


class TestSanitizeFilename:
    def test_normal_name_unchanged(self):
        assert sanitize_filename("My Book") == "My Book"

    def test_removes_forward_slash_and_colon(self):
        assert sanitize_filename("a/b:c") == "a_b_c"

    def test_removes_backslash(self):
        assert sanitize_filename("a\\b") == "a_b"

    def test_removes_null_and_control_chars(self):
        assert sanitize_filename("a\x00b\x01c\x1f") == "abc"

    def test_removes_traversal_dots(self):
        assert sanitize_filename("book..name") == "bookname"

    def test_traversal_with_separators_yields_no_slash_or_dotdot(self):
        result = sanitize_filename("../../etc/passwd")
        assert "/" not in result
        assert ".." not in result

    def test_strips_surrounding_whitespace(self):
        assert sanitize_filename("  Book Title  ") == "Book Title"

    def test_truncates_to_200_chars(self):
        result = sanitize_filename("a" * 300)
        assert len(result) == 200

    def test_empty_string_returns_book(self):
        assert sanitize_filename("") == "book"

    def test_whitespace_only_returns_book(self):
        assert sanitize_filename("   ") == "book"

    def test_only_control_chars_returns_book(self):
        assert sanitize_filename("\x00\x01\x02") == "book"


# ---- calibrate command ------------------------------------------------------


class TestCalibrateCommand:
    def test_calibrate_saves_region_and_display(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "calibrate",
                "--rect",
                "10,20,300,400",
                "--display",
                "1",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code == 0, result.output
        loaded = ConfigStore(config_path).load_calibration()
        assert loaded == (ScreenRegion(x=10, y=20, width=300, height=400), 1)

    def test_calibrate_default_display_is_zero(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            ["calibrate", "--rect", "0,0,100,100", "--config", str(config_path)],
        )

        assert result.exit_code == 0, result.output
        _, display = ConfigStore(config_path).load_calibration()
        assert display == 0

    def test_calibrate_invalid_rect_format_fails(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            ["calibrate", "--rect", "not-a-rect", "--config", str(config_path)],
        )

        assert result.exit_code != 0

    def test_calibrate_invalid_region_does_not_leak_traceback(self, tmp_path):
        """InvalidRegionError should be caught and wrapped as click.ClickException.

        Output must not contain Traceback or internal exception class names.
        """
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            ["calibrate", "--rect", "0,0,0,0", "--config", str(config_path)],
        )

        assert result.exit_code != 0
        # Ensure no raw Python traceback leaked
        assert "Traceback" not in result.output
        assert "InvalidRegionError" not in result.output
        # User-facing error message should be present
        assert "不正な領域指定です" in result.output


# ---- run command --------------------------------------------------------


class TestRunCommandCalibrationGate:
    def test_run_without_calibration_fails(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli, ["run", "--mode", "vertical", "--config", str(config_path)]
        )

        assert result.exit_code != 0
        assert "キャリブレーション" in result.output


class TestRunCommandValidation:
    def test_max_pages_zero_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--max-pages",
                "0",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_jpeg_quality_over_100_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--jpeg-quality",
                "101",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_jpeg_quality_zero_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--jpeg-quality",
                "0",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_stop_after_zero_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--stop-after",
                "0",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_focus_timeout_zero_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--focus-timeout",
                "0",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_focus_timeout_negative_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--focus-timeout",
                "-1",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_diff_threshold_out_of_range_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--diff-threshold",
                "1.5",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_invalid_mode_rejected(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            ["run", "--mode", "diagonal", "--config", str(config_path)],
        )

        assert result.exit_code != 0

    def test_click_turn_without_click_point_fails(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--turn",
                "click",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0


def _patch_run_collaborators():
    """Patch every OS/OCR/PDF-touching collaborator that cli.run() wires up.

    Returns the patch objects as a dict of context managers keyed by name so
    tests can start them together and inspect the mocks afterward.
    """
    return {
        "orchestrator": patch("kindle2pdf.cli.Orchestrator"),
        "window": patch("kindle2pdf.cli.WindowController"),
        "pdf": patch("kindle2pdf.cli.PdfWriter"),
        "checkpoint": patch("kindle2pdf.cli.Checkpoint"),
        "capturer": patch("kindle2pdf.cli.ScreenCapturer"),
        "detector": patch("kindle2pdf.cli.PageDetector"),
        "ocr": patch("kindle2pdf.cli.AppleVisionEngine"),
        "optimizer": patch("kindle2pdf.cli.ImageOptimizer"),
    }


class TestRunCommandWiring:
    def test_run_wires_orchestrator_and_calls_run_once(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path, region=ScreenRegion(x=1, y=2, width=300, height=400))
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "テスト本",
                    "--author",
                    "著者名",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                    "--optimize",
                    "--max-width",
                    "800",
                    "--grayscale",
                    "--jpeg-quality",
                    "70",
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output

        mock_orchestrator_instance = mocks["orchestrator"].return_value
        mock_orchestrator_instance.run.assert_called_once()

        run_config = mock_orchestrator_instance.run.call_args[0][0]
        assert run_config.mode == PageMode.VERTICAL
        assert run_config.title == "テスト本"
        assert run_config.author == "著者名"
        assert run_config.optimize.enabled is True
        assert run_config.optimize.max_width == 800
        assert run_config.optimize.grayscale is True
        assert run_config.optimize.jpeg_quality == 70

        # Title was provided explicitly, so window title lookup must be skipped.
        mock_window_instance = mocks["window"].return_value
        mock_window_instance.get_window_title.assert_not_called()
        mock_window_instance.activate.assert_called_once()

    def test_run_falls_back_to_window_title_when_title_omitted(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["window"].return_value.get_window_title.return_value = "拾った書名"
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "horizontal",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        mocks["window"].return_value.get_window_title.assert_called_once()

        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.title == "拾った書名"

    def test_run_falls_back_to_book_when_no_title_available(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["window"].return_value.get_window_title.return_value = None
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.title == "book"

    def test_run_sanitizes_dangerous_title_for_output_path(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "a/b:c",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output

        pdf_path_arg = mocks["pdf"].call_args[0][0]
        assert pdf_path_arg == output_dir / "a_b_c.pdf"

        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.title == "a_b_c"

    def test_run_click_turn_with_click_point_wires_correctly(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本",
                    "--turn",
                    "click",
                    "--click-point",
                    "123,456",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.click_point == (123, 456)

    def test_run_uses_calibrated_region(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        region = ScreenRegion(x=5, y=6, width=700, height=800)
        _save_calibration(config_path, region=region, display=2)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        orchestrator_kwargs = mocks["orchestrator"].call_args.kwargs
        assert orchestrator_kwargs["region"] == region

    def test_run_non_default_params_wired_correctly(self, tmp_path):
        """Non-default max_pages/stop_after/diff_threshold/ocr must be wired to RunConfig.

        Also verifies that PageDetector is initialized with the custom threshold.
        """
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "horizontal",
                    "--title",
                    "本",
                    "--max-pages",
                    "50",
                    "--stop-after",
                    "3",
                    "--diff-threshold",
                    "0.1",
                    "--ocr",
                    "custom",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output

        # Verify RunConfig has the custom values
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.max_pages == 50
        assert run_config.stop_after == 3
        assert run_config.diff_threshold == 0.1
        assert run_config.ocr == "custom"

        # Verify PageDetector was initialized with the custom threshold
        mocks["detector"].assert_called_once_with(threshold=0.1)

    def test_run_optimize_enabled_by_default(self, tmp_path):
        """Image optimization must default to on (JPEG q80, color) to avoid
        PDFs bloating with lossless PNG output when --optimize is omitted."""
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.optimize.enabled is True
        assert run_config.optimize.jpeg_quality == 80
        assert run_config.optimize.grayscale is False
        assert run_config.optimize.max_width is None

    def test_run_no_optimize_disables_optimization(self, tmp_path):
        """--no-optimize is the escape hatch back to lossless PNG output."""
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                    "--no-optimize",
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.optimize.enabled is False


class TestRunCommandFocusTimeoutWiring:
    """--focus-timeout must reach RunConfig.focus_timeout_seconds, with a
    60.0s default when the option is omitted."""

    def test_focus_timeout_default_wired_to_run_config(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.focus_timeout_seconds == 60.0

    def test_focus_timeout_custom_wired_to_run_config(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--focus-timeout",
                    "15.5",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.focus_timeout_seconds == 15.5


class TestRunCommandCheckpointScope:
    """The checkpoint file must be scoped by title so a second book in the
    same --output-dir does not inherit the first book's resume state."""

    def test_checkpoint_path_includes_title(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            result = CliRunner().invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本A",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        checkpoint_path = str(mocks["checkpoint"].call_args[0][0])
        assert "本A" in checkpoint_path
        assert checkpoint_path.endswith(".checkpoint.json")


class TestRunCommandErrorHandling:
    """Pipeline failures during run must surface as clean CLI errors (no raw
    traceback) and the PDF handle must be released."""

    def _invoke_with_run_side_effect(self, tmp_path, side_effect):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["orchestrator"].return_value.run.side_effect = side_effect
        try:
            result = CliRunner().invoke(
                cli,
                [
                    "run",
                    "--mode",
                    "vertical",
                    "--title",
                    "本",
                    "--output-dir",
                    str(output_dir),
                    "--config",
                    str(config_path),
                ],
            )
        finally:
            for p in patches.values():
                p.stop()
        return result, mocks

    def test_zero_page_runtime_error_becomes_clean_click_error(self, tmp_path):
        result, mocks = self._invoke_with_run_side_effect(
            tmp_path, RuntimeError("No pages were captured; refusing to finalize.")
        )
        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "RuntimeError" not in result.output
        assert "No pages were captured" in result.output
        # PDF handle released even though run() raised.
        mocks["pdf"].return_value.close.assert_called_once()

    def test_subprocess_error_becomes_clean_click_error(self, tmp_path):
        result, mocks = self._invoke_with_run_side_effect(
            tmp_path, subprocess.CalledProcessError(1, "screencapture")
        )
        assert result.exit_code != 0
        assert "Traceback" not in result.output
        mocks["pdf"].return_value.close.assert_called_once()

    def test_value_error_becomes_clean_click_error(self, tmp_path):
        """ValueError from orchestrator (e.g., calibration failure) must become a clean CLI error.

        screen_capturer.resolve_display raises ValueError when a calibrated region
        is not fully contained by any known display (monitor configuration changed
        since calibration).
        """
        result, mocks = self._invoke_with_run_side_effect(
            tmp_path,
            ValueError(
                "Region ScreenRegion(x=0, y=0, width=100, height=200) is not fully "
                "contained by any known display. Displays may have been reconfigured "
                "since calibration; run `kindle2pdf calibrate` again."
            ),
        )
        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "ValueError" not in result.output
        assert "calibrate" in result.output
        mocks["pdf"].return_value.close.assert_called_once()
