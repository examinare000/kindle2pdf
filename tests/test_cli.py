"""Tests for the kindle2pdf CLI (calibrate / run commands).

Pure helpers (parse_region, parse_click_point, sanitize_filename) are tested
directly. Command wiring is tested via click.testing.CliRunner, with all
OS-touching collaborators (the platform_factory dispatch functions, PdfWriter,
Orchestrator, ...) patched out so no real capture/OCR/PDF generation ever runs.
"""

import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import click
import fitz
import pytest
from click.testing import CliRunner
from PIL import Image

from kindle2pdf.calibrator import Calibrator
from kindle2pdf.cli import cli, parse_click_point, parse_region, sanitize_filename
from kindle2pdf.config_store import ConfigStore
from kindle2pdf.models import OcrResult, OcrWord, PageMode, Rect, ScreenRegion
from kindle2pdf.pdf_writer import PdfWriter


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
    """No saved calibration is only ever tolerated on win32 (auto scan-region
    derivation); every other platform must still hard-require `calibrate`,
    exactly as before this feature existed anywhere.

    sys.platform is monkeypatched (via platform_factory.sys, matching every
    other platform-dispatch test in this suite) rather than relying on
    whatever OS actually runs the test, so this assertion holds
    deterministically regardless of the host running the suite.
    """

    def test_run_without_calibration_on_non_windows_requires_calibrate(
        self, tmp_path, monkeypatch
    ):
        from kindle2pdf import platform_factory

        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")
        fake_window = type(
            "FakeWindow",
            (),
            {"get_window_title": lambda self: "本", "activate": lambda self: None},
        )()
        monkeypatch.setattr("kindle2pdf.cli.create_window_controller", lambda: fake_window)
        monkeypatch.setattr(
            "kindle2pdf.cli.create_ocr_engine", lambda name, mode, quality="speed": object()
        )

        result = runner.invoke(
            cli, ["run", "--mode", "vertical", "--config", str(config_path)]
        )

        assert result.exit_code != 0
        assert "キャリブレーション" in result.output


class TestRunCommandAutoScanRegion:
    """Windows では calibrate が無くても `platform_factory.auto_scan_region`
    経由でウィンドウから自動導出した領域が使われる。"""

    def test_no_calibration_uses_auto_scan_region_result(self, tmp_path, monkeypatch):
        config_path = tmp_path / "calibration.json"
        output_dir = tmp_path / "output"
        derived_region = ScreenRegion(x=1, y=2, width=300, height=400)

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["window"].return_value.get_window_title.return_value = "本"
        try:
            monkeypatch.setattr(
                "kindle2pdf.cli.auto_scan_region", lambda window: derived_region
            )
            result = CliRunner().invoke(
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
        orchestrator_kwargs = mocks["orchestrator"].call_args.kwargs
        assert orchestrator_kwargs["region"] == derived_region

    def test_no_calibration_and_auto_scan_region_failure_becomes_clean_error(
        self, tmp_path, monkeypatch
    ):
        """On a platform without auto-derivation (e.g. darwin), or a win32
        host that cannot find the Kindle window, auto_scan_region raises
        RuntimeError -- this must surface as a clean click.ClickException,
        not a raw traceback, matching every other RuntimeError-to-
        ClickException conversion in this command."""
        config_path = tmp_path / "calibration.json"
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:

            def _raise_calibrate_required(window):
                raise RuntimeError(
                    "キャリブレーション未設定です。先に calibrate を実行してください。"
                )

            monkeypatch.setattr(
                "kindle2pdf.cli.auto_scan_region", _raise_calibrate_required
            )
            result = CliRunner().invoke(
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

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "RuntimeError" not in result.output
        assert "キャリブレーション" in result.output
        mocks["orchestrator"].assert_not_called()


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

    def test_invalid_ocr_choice_rejected(self, tmp_path):
        """--ocr only accepts "apple"/"ndl"; anything else is a usage error."""
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            ["run", "--mode", "horizontal", "--ocr", "bogus", "--config", str(config_path)],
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

    def test_ocr_invalid_choice_rejected(self, tmp_path):
        """--ocr is restricted to the click.Choice(["apple", "windows"]) set."""
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--ocr",
                "bogus",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0


# ---- --ocr platform dispatch / default -------------------------------------


class TestRunCommandOcrPlatformDispatch:
    """--ocr's platform-dependent default and the create_ocr_engine ValueError
    guidance surfacing as a clean CLI error (no raw traceback)."""

    def test_default_ocr_uses_default_ocr_engine_name(self, tmp_path):
        """With --ocr omitted, the default comes from default_ocr_engine_name(),
        looked up fresh (not captured at import time) so tests can patch it."""
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            with patch("kindle2pdf.cli.default_ocr_engine_name", return_value="windows"):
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
        assert run_config.ocr == "windows"

    def test_apple_ocr_on_win32_raises_clean_error(self, tmp_path, monkeypatch):
        """create_ocr_engine's platform-guidance ValueError ("apple" requested
        on win32) must surface as a clean click.ClickException, not a raw
        traceback, and must be raised before window.activate() (fail fast)."""
        from kindle2pdf import platform_factory

        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        fake_window = type(
            "FakeWindow", (), {"get_window_title": lambda self: "本", "activate": lambda self: None}
        )()
        monkeypatch.setattr("kindle2pdf.cli.create_window_controller", lambda: fake_window)

        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--ocr",
                "apple",
                "--output-dir",
                str(output_dir),
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "ValueError" not in result.output
        assert "windows" in result.output


class TestRunCommandOcrQuality:
    """--ocr-quality controls yomitoku's vertical text_recognizer model on
    Windows (create_ocr_engine's `quality` kwarg); see
    windows_ocr._VERTICAL_RECOGNIZER_MODELS for the speed/accuracy benchmark
    backing the default."""

    def test_ocr_quality_invalid_choice_rejected(self, tmp_path):
        """--ocr-quality is restricted to click.Choice(["speed", "accuracy"])."""
        config_path = tmp_path / "calibration.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "vertical",
                "--ocr-quality",
                "bogus",
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0

    def test_default_ocr_quality_is_speed(self, tmp_path):
        """With --ocr-quality omitted, create_ocr_engine receives quality="speed"."""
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
        assert mocks["ocr"].call_args.kwargs["quality"] == "speed"

    def test_ocr_quality_accuracy_reaches_create_ocr_engine(self, tmp_path):
        """--ocr-quality accuracy must reach create_ocr_engine's quality kwarg,
        opting back into yomitoku's old high-accuracy default model."""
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
                    "--ocr-quality",
                    "accuracy",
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
        assert mocks["ocr"].call_args.kwargs["quality"] == "accuracy"


class TestRunCommandFactoryErrorHandling:
    """create_window_controller()/create_capturer() RuntimeErrors (e.g. an
    unsupported platform, per platform_factory.py) must surface as a clean
    click.ClickException, not a raw traceback -- consistent with how
    create_ocr_engine and window.activate() are already handled."""

    def test_create_window_controller_runtime_error_becomes_clean_error(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["window"].side_effect = RuntimeError(
            "サポートされていないプラットフォームです: linux"
        )
        try:
            result = CliRunner().invoke(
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

        assert result.exit_code != 0
        # A bare (unwrapped) exception propagating through Click's CliRunner
        # produces EMPTY output (no "Error: ..." line, no traceback text
        # either) -- so asserting the absence of "Traceback"/"RuntimeError"
        # would pass trivially whether or not the exception is wrapped.
        # Asserting the friendly message text actually appears in the
        # output is the only way to confirm click.ClickException wrapping
        # (which renders "Error: {message}") really happened.
        assert "サポートされていないプラットフォームです" in result.output
        assert "Traceback" not in result.output

    def test_create_capturer_runtime_error_becomes_clean_error(self, tmp_path):
        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        patches = _patch_run_collaborators()
        mocks = {name: p.start() for name, p in patches.items()}
        mocks["capturer"].side_effect = RuntimeError(
            "サポートされていないプラットフォームです: linux"
        )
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

        assert result.exit_code != 0
        assert "サポートされていないプラットフォームです" in result.output
        assert "Traceback" not in result.output


def _patch_run_collaborators():
    """Patch every OS/OCR/PDF-touching collaborator that cli.run() wires up.

    Returns the patch objects as a dict of context managers keyed by name so
    tests can start them together and inspect the mocks afterward. window,
    capturer, and ocr patch the platform_factory dispatch *functions* (not
    concrete classes) as imported into cli's namespace, since cli.py builds
    them via create_window_controller()/create_capturer()/create_ocr_engine()
    rather than instantiating WindowController/ScreenCapturer/AppleVisionEngine
    directly.
    """
    return {
        "orchestrator": patch("kindle2pdf.cli.Orchestrator"),
        "window": patch("kindle2pdf.cli.create_window_controller"),
        "pdf": patch("kindle2pdf.cli.PdfWriter"),
        "checkpoint": patch("kindle2pdf.cli.Checkpoint"),
        "capturer": patch("kindle2pdf.cli.create_capturer"),
        "detector": patch("kindle2pdf.cli.PageDetector"),
        "ocr": patch("kindle2pdf.cli.create_ocr_engine"),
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

        --ocr uses "ndl" (rather than an arbitrary placeholder string) because
        --ocr is a click.Choice restricted to "apple"/"windows"/"ndl". Actual
        engine construction (including ndl's `ndlocr-lite` presence check) is
        handled by create_ocr_engine(), which _patch_run_collaborators() mocks
        out entirely -- cli.py itself no longer knows which --ocr values need
        preflighting, so no extra ndl-specific patching is needed here.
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
                    "ndl",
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
        assert run_config.ocr == "ndl"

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


class TestRunCommandOcrSelection:
    """--ocr ndl's eager gating on ndlocr-lite's presence now lives in
    create_ocr_engine() (platform_factory.py), not cli.py -- ndl is
    platform-neutral (unlike apple/windows) so it needs no sys.platform
    branch, but still preflights the external CLI's availability before
    capture starts. cli.py's only remaining job for --ocr is calling
    create_ocr_engine() and turning its ValueError into a clean
    click.ClickException (already covered generically by
    TestRunCommandOcrPlatformDispatch.test_apple_ocr_on_win32_raises_clean_error);
    these tests confirm that same wrapping also applies to the ndl path, and
    that a real NdlOcrEngine (not AppleVisionEngine) reaches Orchestrator."""

    def test_ndl_missing_executable_fails_before_capture(self, tmp_path, monkeypatch):
        """Missing ndlocr-lite must raise a clean CLI error (ValueError from
        create_ocr_engine wrapped as click.ClickException by cli.py), raised
        before window.activate() -- capture must never be attempted."""
        from kindle2pdf import platform_factory

        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        monkeypatch.setattr(platform_factory.shutil, "which", lambda name: None)
        fake_window = type(
            "FakeWindow", (), {"get_window_title": lambda self: "本", "activate": lambda self: None}
        )()
        monkeypatch.setattr("kindle2pdf.cli.create_window_controller", lambda: fake_window)

        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "run",
                "--mode",
                "horizontal",
                "--title",
                "本",
                "--ocr",
                "ndl",
                "--output-dir",
                str(output_dir),
                "--config",
                str(config_path),
            ],
        )

        assert result.exit_code != 0
        assert "Traceback" not in result.output
        assert "NDLOCR-Lite" in result.output

    def test_ndl_available_wires_ndl_engine_into_orchestrator(self, tmp_path, monkeypatch):
        """--ocr ndl with ndlocr-lite available constructs a real NdlOcrEngine
        (not AppleVisionEngine) and passes it to Orchestrator."""
        from kindle2pdf.ocr.ndl import NdlOcrEngine

        config_path = tmp_path / "calibration.json"
        _save_calibration(config_path)
        output_dir = tmp_path / "output"

        # Let the real create_ocr_engine()/NdlOcrEngine run (unlike other
        # --ocr tests, which mock create_ocr_engine wholesale via
        # _patch_run_collaborators) so this test exercises the actual ndl
        # wiring end to end; only the external CLI presence check is faked.
        patches = _patch_run_collaborators()
        del patches["ocr"]
        mocks = {name: p.start() for name, p in patches.items()}
        monkeypatch.setattr(
            "kindle2pdf.platform_factory.shutil.which",
            lambda name: "/usr/local/bin/ndlocr-lite",
        )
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
                    "--ocr",
                    "ndl",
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
        assert isinstance(orchestrator_kwargs["ocr"], NdlOcrEngine)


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


class TestRunCommandDropLastPageWiring:
    """--drop-last-page/--keep-last-page must reach RunConfig.drop_last_page,
    defaulting to True when the option is omitted."""

    def test_default_wires_drop_last_page_true(self, tmp_path):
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
        assert run_config.drop_last_page is True

    def test_keep_last_page_wires_drop_last_page_false(self, tmp_path):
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
                    "--keep-last-page",
                ],
            )
        finally:
            for p in patches.values():
                p.stop()

        assert result.exit_code == 0, result.output
        run_config = mocks["orchestrator"].return_value.run.call_args[0][0]
        assert run_config.drop_last_page is False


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


# ---- compact command --------------------------------------------------------


def _make_png_bytes(size: tuple[int, int] = (100, 100), color: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """Create a small PNG image and return its encoded bytes."""
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _build_source_pdf(path: Path, image_bytes: bytes | None = None, page_px: tuple[int, int] = (100, 100)) -> None:
    """Build a minimal 1-page real PDF at `path` for use as `compact` input."""
    writer = PdfWriter(path)
    writer.add_page(
        image_bytes=image_bytes if image_bytes is not None else _make_png_bytes(page_px),
        page_size_pt=(page_px[0] * 0.75, page_px[1] * 0.75),
        ocr_result=OcrResult(
            words=[OcrWord(text="検索可能", bbox=Rect(x=5, y=5, width=50, height=20), confidence=0.9)]
        ),
        ocr_image_px_size=page_px,
        mode=PageMode.HORIZONTAL,
    )
    writer.finalize(title=None, author=None)


class TestCompactCommandEndToEnd:
    """compact runs against a real PdfWriter-built PDF (no mocking of
    compact_pdf), matching the spec's verification points: page_count
    preserved, text preserved, image format per --recompress, size shrinks."""

    def test_missing_input_file_rejected(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["compact", str(tmp_path / "does_not_exist.pdf")])
        assert result.exit_code != 0

    def test_in_place_default_preserves_page_count_and_text(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        _build_source_pdf(input_path)
        runner = CliRunner()

        result = runner.invoke(cli, ["compact", str(input_path)])

        assert result.exit_code == 0, result.output
        doc = fitz.open(input_path)
        assert doc.page_count == 1
        text = doc[0].get_text()
        doc.close()
        assert "検索可能" in text

    def test_in_place_echoes_size_before_and_after(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        _build_source_pdf(input_path)
        runner = CliRunner()

        result = runner.invoke(cli, ["compact", str(input_path)])

        assert result.exit_code == 0, result.output
        assert "MB" in result.output
        assert "->" in result.output

    def test_with_output_leaves_original_file_untouched(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)
        original_bytes = input_path.read_bytes()
        runner = CliRunner()

        result = runner.invoke(
            cli, ["compact", str(input_path), "--output", str(output_path)]
        )

        assert result.exit_code == 0, result.output
        assert input_path.read_bytes() == original_bytes
        assert output_path.exists()

        doc = fitz.open(output_path)
        assert doc.page_count == 1
        text = doc[0].get_text()
        doc.close()
        assert "検索可能" in text

    def test_recompress_default_converts_image_to_jpeg(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)
        runner = CliRunner()

        result = runner.invoke(
            cli, ["compact", str(input_path), "--output", str(output_path)]
        )

        assert result.exit_code == 0, result.output
        doc = fitz.open(output_path)
        xref = doc[0].get_images(full=True)[0][0]
        ext = doc.extract_image(xref)["ext"]
        doc.close()
        assert ext == "jpeg"

    def test_output_same_as_input_raises_clean_error(self, tmp_path):
        """--output に入力と同一パスを指定するとトレースバック非露出で error.

        PyMuPDF の ValueError（"save to original must be incremental"）を
        click.ClickException で wrap し、ユーザー向けメッセージを返す。
        """
        input_path = tmp_path / "book.pdf"
        _build_source_pdf(input_path)
        runner = CliRunner()

        # --output に同じファイルパスを指定（シンボリックリンク経由を含む対応のため resolve() 使用）
        result = runner.invoke(
            cli, ["compact", str(input_path), "--output", str(input_path)]
        )

        assert result.exit_code != 0
        # Traceback や Python 例外クラス名が漏れていないこと
        assert "Traceback" not in result.output
        assert "ValueError" not in result.output
        # ユーザー向けメッセージが表示されていること
        assert "--output には入力と異なるパス" in result.output or "in-place" in result.output

    def test_no_recompress_keeps_original_png_format(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "compact",
                str(input_path),
                "--output",
                str(output_path),
                "--no-recompress",
            ],
        )

        assert result.exit_code == 0, result.output
        doc = fitz.open(output_path)
        xref = doc[0].get_images(full=True)[0][0]
        ext = doc.extract_image(xref)["ext"]
        doc.close()
        assert ext == "png"


def _patch_compact_pdf(written_bytes: bytes = b"%PDF-1.7 fake compacted bytes"):
    """Patch kindle2pdf.cli.compact_pdf so no real fitz work happens; the
    fake instead writes `written_bytes` to whatever destination path it was
    called with, so the CLI's downstream os.replace/size-echo logic still
    has a real file on disk to operate on."""

    def _fake_compact(input_path, output_path, recompress, optimize_config):
        Path(output_path).write_bytes(written_bytes)

    return patch("kindle2pdf.cli.compact_pdf", side_effect=_fake_compact)


class TestCompactCommandWiring:
    """Option -> OptimizeConfig/target-path wiring, verified against a
    patched compact_pdf so these tests focus purely on CLI plumbing."""

    def test_options_wire_into_optimize_config(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)

        with _patch_compact_pdf() as mock_compact:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "compact",
                    str(input_path),
                    "--output",
                    str(output_path),
                    "--jpeg-quality",
                    "55",
                    "--grayscale",
                    "--max-width",
                    "640",
                ],
            )

        assert result.exit_code == 0, result.output
        call_args = mock_compact.call_args[0]
        _in_arg, _out_arg, recompress_arg, optimize_config_arg = call_args
        assert recompress_arg is True
        assert optimize_config_arg.enabled is True
        assert optimize_config_arg.jpeg_quality == 55
        assert optimize_config_arg.grayscale is True
        assert optimize_config_arg.max_width == 640

    def test_no_recompress_flag_wires_recompress_false(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)

        with _patch_compact_pdf() as mock_compact:
            runner = CliRunner()
            result = runner.invoke(
                cli,
                [
                    "compact",
                    str(input_path),
                    "--output",
                    str(output_path),
                    "--no-recompress",
                ],
            )

        assert result.exit_code == 0, result.output
        _in_arg, _out_arg, recompress_arg, optimize_config_arg = mock_compact.call_args[0]
        assert recompress_arg is False
        assert optimize_config_arg.enabled is False

    def test_with_output_target_is_output_path_directly(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)

        with _patch_compact_pdf() as mock_compact:
            runner = CliRunner()
            result = runner.invoke(
                cli, ["compact", str(input_path), "--output", str(output_path)]
            )

        assert result.exit_code == 0, result.output
        in_arg, out_arg, _recompress_arg, _optimize_config_arg = mock_compact.call_args[0]
        assert Path(in_arg) == input_path
        assert Path(out_arg) == output_path

    def test_in_place_uses_tmp_path_then_replaces_original(self, tmp_path):
        input_path = tmp_path / "book.pdf"
        _build_source_pdf(input_path)
        fake_bytes = b"%PDF-1.7 fake in-place compacted bytes"

        with _patch_compact_pdf(fake_bytes) as mock_compact:
            runner = CliRunner()
            result = runner.invoke(cli, ["compact", str(input_path)])

        assert result.exit_code == 0, result.output
        in_arg, out_arg, _recompress_arg, _optimize_config_arg = mock_compact.call_args[0]
        assert Path(in_arg) == input_path
        assert Path(out_arg) == input_path.with_name(input_path.name + ".tmp")

        # The tmp target was replaced onto input_path; no leftover tmp file.
        assert not Path(out_arg).exists()
        assert input_path.read_bytes() == fake_bytes

    def test_compact_pdf_exception_becomes_clean_click_error(self, tmp_path):
        """compact_pdf が例外を投げたとき、それを click.ClickException でラップする.

        トレースバック露出なし、ユーザー向けメッセージ表示、exit_code != 0。
        """
        input_path = tmp_path / "book.pdf"
        output_path = tmp_path / "compacted.pdf"
        _build_source_pdf(input_path)

        def _fake_compact_raises(input_p, output_p, recompress, optimize_config):
            raise ValueError("Test: simulated PDF corruption")

        with patch("kindle2pdf.cli.compact_pdf", side_effect=_fake_compact_raises):
            runner = CliRunner()
            result = runner.invoke(
                cli, ["compact", str(input_path), "--output", str(output_path)]
            )

        assert result.exit_code != 0
        # Traceback や Python 例外クラス名が漏れていないこと
        assert "Traceback" not in result.output
        assert "ValueError" not in result.output
        # ユーザー向けメッセージが表示されていること
        assert "PDF 圧縮に失敗しました" in result.output
