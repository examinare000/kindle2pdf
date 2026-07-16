"""Tests for the NDLOCR-Lite (external CLI, subprocess) OCR engine adapter."""

import json
from pathlib import Path

import pytest
from PIL import Image

from kindle2pdf.models import PageMode, Rect
from kindle2pdf.ocr import ndl
from kindle2pdf.ocr.ndl import NdlOcrEngine, _bbox_from_bounding_box, _run_ndlocr_cli


def _write_fixture_json(output_dir: Path, image_path: Path, contents: list[dict]) -> None:
    """Write a fixture NDLOCR-Lite JSON output file for `image_path` into `output_dir`.

    Mirrors the real CLI's naming contract: <output_dir>/<image stem>.json.
    """
    json_path = output_dir / f"{Path(image_path).stem}.json"
    json_path.write_text(
        json.dumps(
            {
                "contents": [contents],
                "imginfo": {"img_width": 1000, "img_height": 1400, "img_path": "", "img_name": ""},
            }
        ),
        encoding="utf-8",
    )


def _line(text: str, bounding_box: list[list[float]], confidence: float = 0.95) -> dict:
    return {
        "boundingBox": bounding_box,
        "id": 0,
        "isVertical": "false",
        "text": text,
        "isTextline": "true",
        "confidence": confidence,
        "class_index": 1,
    }


class TestBboxFromBoundingBox:
    """Test conversion from NDLOCR-Lite's 4-point boundingBox to a pixel Rect."""

    def test_known_example(self) -> None:
        """4 corner points of a 100x20 box anchored at (10,20) -> Rect(10,20,100,20)."""
        bbox = [[10, 20], [10, 40], [110, 20], [110, 40]]

        rect = _bbox_from_bounding_box(bbox)

        assert rect == Rect(x=10, y=20, width=100, height=20)

    def test_thin_bbox_width_height_clamped_to_one(self) -> None:
        """A degenerate (zero-extent) bbox must still yield a positive-extent Rect."""
        bbox = [[5, 5], [5, 5], [5, 5], [5, 5]]

        rect = _bbox_from_bounding_box(bbox)

        assert rect.width == 1
        assert rect.height == 1


class TestNdlOcrEngineInit:
    def test_default_command(self) -> None:
        engine = NdlOcrEngine()
        assert engine.command == "ndlocr-lite"

    def test_custom_command(self) -> None:
        engine = NdlOcrEngine(command="/opt/ndlocr/bin/ndlocr-lite")
        assert engine.command == "/opt/ndlocr/bin/ndlocr-lite"


class TestNdlOcrEngineRecognize:
    """Test NdlOcrEngine.recognize(), with _run_ndlocr_cli monkeypatched.

    _run_ndlocr_cli is faked to write a fixture JSON into the output_dir it
    receives, so the real external CLI is never invoked.
    """

    def test_maps_json_to_ocr_result_preserving_order_and_skipping_empty_text(
        self, monkeypatch
    ) -> None:
        contents = [
            _line("一行目", [[10, 20], [10, 40], [110, 20], [110, 40]], confidence=0.91),
            _line("", [[10, 50], [10, 70], [110, 50], [110, 70]], confidence=0.5),
            _line("二行目", [[10, 80], [10, 100], [110, 80], [110, 100]], confidence=0.88),
        ]

        def fake_run(command, image_path, output_dir, enable_tcy):
            _write_fixture_json(output_dir, image_path, contents)

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (1000, 1400))
        result = engine.recognize(image, PageMode.HORIZONTAL)

        # Empty-text row skipped; remaining two rows keep NDLOCR's own order.
        assert [w.text for w in result.words] == ["一行目", "二行目"]
        assert result.words[0].bbox == Rect(x=10, y=20, width=100, height=20)
        assert result.words[0].confidence == 0.91
        assert result.words[1].bbox == Rect(x=10, y=80, width=100, height=20)

    def test_vertical_mode_passes_enable_tcy_true(self, monkeypatch) -> None:
        captured = {}

        def fake_run(command, image_path, output_dir, enable_tcy):
            captured["enable_tcy"] = enable_tcy
            _write_fixture_json(output_dir, image_path, [])

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))
        engine.recognize(image, PageMode.VERTICAL)

        assert captured["enable_tcy"] is True

    def test_horizontal_mode_passes_enable_tcy_false(self, monkeypatch) -> None:
        captured = {}

        def fake_run(command, image_path, output_dir, enable_tcy):
            captured["enable_tcy"] = enable_tcy
            _write_fixture_json(output_dir, image_path, [])

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))
        engine.recognize(image, PageMode.HORIZONTAL)

        assert captured["enable_tcy"] is False

    def test_uses_configured_command(self, monkeypatch) -> None:
        captured = {}

        def fake_run(command, image_path, output_dir, enable_tcy):
            captured["command"] = command
            _write_fixture_json(output_dir, image_path, [])

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine(command="custom-ndlocr")
        image = Image.new("RGB", (100, 100))
        engine.recognize(image, PageMode.HORIZONTAL)

        assert captured["command"] == "custom-ndlocr"

    def test_command_not_found_raises_runtime_error_with_install_instructions(
        self, monkeypatch
    ) -> None:
        def fake_run(command, image_path, output_dir, enable_tcy):
            raise FileNotFoundError(command)

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError) as exc_info:
            engine.recognize(image, PageMode.HORIZONTAL)

        message = str(exc_info.value)
        assert "NDLOCR-Lite" in message
        assert "uv tool install" in message
        assert "ndlocr-lite" in message

    def test_nonzero_exit_raises_runtime_error_including_stderr(self, monkeypatch) -> None:
        def fake_run(command, image_path, output_dir, enable_tcy):
            raise RuntimeError("exit code 1: something went wrong on stderr")

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="something went wrong on stderr"):
            engine.recognize(image, PageMode.HORIZONTAL)

    def test_missing_output_json_raises_runtime_error(self, monkeypatch) -> None:
        def fake_run(command, image_path, output_dir, enable_tcy):
            pass  # CLI "succeeds" but writes nothing -- simulates a broken install.

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="NDLOCR-Lite"):
            engine.recognize(image, PageMode.HORIZONTAL)

    def test_malformed_json_raises_runtime_error(self, monkeypatch) -> None:
        def fake_run(command, image_path, output_dir, enable_tcy):
            json_path = output_dir / f"{Path(image_path).stem}.json"
            json_path.write_text(json.dumps({"unexpected": "shape"}), encoding="utf-8")

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="NDLOCR-Lite"):
            engine.recognize(image, PageMode.HORIZONTAL)

    def test_missing_text_key_in_line_raises_runtime_error(self, monkeypatch) -> None:
        """Line dict without 'text' key should raise RuntimeError (malformed JSON contract)."""
        contents = [
            {
                "boundingBox": [[10, 20], [10, 40], [110, 20], [110, 40]],
                "id": 0,
                "isVertical": "false",
                # 'text' key is missing
                "isTextline": "true",
                "confidence": 0.95,
                "class_index": 1,
            }
        ]

        def fake_run(command, image_path, output_dir, enable_tcy):
            _write_fixture_json(output_dir, image_path, contents)

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="NDLOCR-Lite の出力JSONの構造が不正です"):
            engine.recognize(image, PageMode.HORIZONTAL)

    def test_missing_bounding_box_key_in_line_raises_runtime_error(self, monkeypatch) -> None:
        """Line dict without 'boundingBox' key should raise RuntimeError."""
        contents = [
            {
                # 'boundingBox' key is missing
                "id": 0,
                "isVertical": "false",
                "text": "テスト",
                "isTextline": "true",
                "confidence": 0.95,
                "class_index": 1,
            }
        ]

        def fake_run(command, image_path, output_dir, enable_tcy):
            _write_fixture_json(output_dir, image_path, contents)

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="NDLOCR-Lite の出力JSONの構造が不正です"):
            engine.recognize(image, PageMode.HORIZONTAL)

    def test_missing_confidence_key_in_line_raises_runtime_error(self, monkeypatch) -> None:
        """Line dict without 'confidence' key should raise RuntimeError."""
        contents = [
            {
                "boundingBox": [[10, 20], [10, 40], [110, 20], [110, 40]],
                "id": 0,
                "isVertical": "false",
                "text": "テスト",
                "isTextline": "true",
                # 'confidence' key is missing
                "class_index": 1,
            }
        ]

        def fake_run(command, image_path, output_dir, enable_tcy):
            _write_fixture_json(output_dir, image_path, contents)

        monkeypatch.setattr(ndl, "_run_ndlocr_cli", fake_run)

        engine = NdlOcrEngine()
        image = Image.new("RGB", (100, 100))

        with pytest.raises(RuntimeError, match="NDLOCR-Lite の出力JSONの構造が不正です"):
            engine.recognize(image, PageMode.HORIZONTAL)


class TestRunNdlocrCliDispatch:
    """Test _run_ndlocr_cli's subprocess argument construction and error mapping.

    subprocess.run is monkeypatched (module-level, mirroring
    apple_vision._recognize_raw's isolation pattern) so no real CLI runs.
    """

    def test_builds_args_without_enable_tcy(self, monkeypatch, tmp_path) -> None:
        captured = {}

        def fake_subprocess_run(args, check, capture_output, text):
            captured["args"] = args
            captured["check"] = check
            captured["capture_output"] = capture_output
            captured["text"] = text

            class _Result:
                returncode = 0
                stderr = ""

            return _Result()

        monkeypatch.setattr(ndl.subprocess, "run", fake_subprocess_run)

        image_path = tmp_path / "page.png"
        output_dir = tmp_path

        _run_ndlocr_cli("ndlocr-lite", image_path, output_dir, enable_tcy=False)

        assert captured["args"] == [
            "ndlocr-lite",
            "--sourceimg",
            str(image_path),
            "--output",
            str(output_dir),
            "--json-only",
        ]
        assert captured["check"] is False
        assert captured["capture_output"] is True

    def test_builds_args_with_enable_tcy(self, monkeypatch, tmp_path) -> None:
        captured = {}

        def fake_subprocess_run(args, check, capture_output, text):
            captured["args"] = args

            class _Result:
                returncode = 0
                stderr = ""

            return _Result()

        monkeypatch.setattr(ndl.subprocess, "run", fake_subprocess_run)

        image_path = tmp_path / "page.png"
        _run_ndlocr_cli("ndlocr-lite", image_path, tmp_path, enable_tcy=True)

        assert captured["args"][-1] == "--enable-tcy"

    def test_nonzero_returncode_raises_runtime_error_with_stderr(self, monkeypatch, tmp_path) -> None:
        def fake_subprocess_run(args, check, capture_output, text):
            class _Result:
                returncode = 1
                stderr = "boom: unreadable image"

            return _Result()

        monkeypatch.setattr(ndl.subprocess, "run", fake_subprocess_run)

        with pytest.raises(RuntimeError, match="boom: unreadable image"):
            _run_ndlocr_cli("ndlocr-lite", tmp_path / "page.png", tmp_path, enable_tcy=False)

    def test_command_not_found_propagates_file_not_found_error(self, monkeypatch, tmp_path) -> None:
        def fake_subprocess_run(args, check, capture_output, text):
            raise FileNotFoundError("ndlocr-lite")

        monkeypatch.setattr(ndl.subprocess, "run", fake_subprocess_run)

        with pytest.raises(FileNotFoundError):
            _run_ndlocr_cli("ndlocr-lite", tmp_path / "page.png", tmp_path, enable_tcy=False)
