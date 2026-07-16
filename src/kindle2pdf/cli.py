"""CLI entry point for kindle2pdf.

Wires the already-implemented building blocks (calibration, capture,
detection, OCR, optimization, PDF writing, window control, checkpointing)
into two user-facing commands: `calibrate` (record the Kindle window's
capture region) and `run` (drive the capture -> OCR -> PDF pipeline).
"""

import os
import re
import subprocess
from pathlib import Path

import click

from kindle2pdf.calibrator import Calibrator, InvalidRegionError
from kindle2pdf.checkpoint import Checkpoint
from kindle2pdf.config_store import ConfigStore
from kindle2pdf.image_optimizer import ImageOptimizer
from kindle2pdf.models import (
    OptimizeConfig,
    PageMode,
    RunConfig,
    ScreenRegion,
    TurnDirection,
    TurnMethod,
)
from kindle2pdf.orchestrator import Orchestrator
from kindle2pdf.page_detector import PageDetector
from kindle2pdf.pdf_writer import PdfWriter, compact_pdf

# Platform-specific collaborators (screen capture, window control, OCR
# engine) are never imported/instantiated directly here; platform_factory
# dispatches to the concrete darwin/win32 implementation at call time, so
# this module itself stays importable (and testable) on any OS.
from kindle2pdf.platform_factory import (
    auto_scan_region,
    bootstrap_platform,
    create_capturer,
    create_ocr_engine,
    create_window_controller,
    default_ocr_engine_name,
)

# Default calibration config location. A plain module-level Path
# construction has no filesystem side effects, so this is safe at import
# time; tests override it per-invocation via `--config`.
_DEFAULT_CONFIG_PATH = Path.home() / ".config" / "kindle2pdf" / "calibration.json"

# Filename safety limits for sanitize_filename().
_MAX_FILENAME_LENGTH = 200
_PATH_SEPARATOR_CHARS = re.compile(r"[/\\:]")


def parse_region(value: str) -> ScreenRegion:
    """Parse a "x,y,width,height" string into a ScreenRegion.

    Args:
        value: Comma-separated region string, e.g. "0,0,600,800".

    Returns:
        The parsed ScreenRegion.

    Raises:
        click.BadParameter: If value does not have exactly 4 comma-separated
            integer components.
    """
    parts = value.split(",")
    if len(parts) != 4:
        raise click.BadParameter(
            f'"{value}" は "x,y,width,height" 形式で指定してください。'
        )
    try:
        x, y, width, height = (int(p) for p in parts)
    except ValueError:
        raise click.BadParameter(
            f'"{value}" は整数のみで構成してください（例: "0,0,600,800"）。'
        )
    return ScreenRegion(x=x, y=y, width=width, height=height)


def parse_click_point(value: str) -> tuple[int, int]:
    """Parse a "x,y" string into an (x, y) integer tuple.

    Args:
        value: Comma-separated point string, e.g. "100,200".

    Returns:
        The parsed (x, y) tuple.

    Raises:
        click.BadParameter: If value does not have exactly 2 comma-separated
            integer components.
    """
    parts = value.split(",")
    if len(parts) != 2:
        raise click.BadParameter(f'"{value}" は "x,y" 形式で指定してください。')
    try:
        x, y = (int(p) for p in parts)
    except ValueError:
        raise click.BadParameter(
            f'"{value}" は整数のみで構成してください（例: "100,200"）。'
        )
    return (x, y)


def sanitize_filename(name: str) -> str:
    """Sanitize a book title into a safe filename component.

    Strips NUL/control characters, replaces path separators (/, \\, :)
    with "_", removes ".." traversal sequences, trims surrounding
    whitespace, and caps the length. Falls back to "book" if nothing
    usable remains.

    Args:
        name: Raw book title (untrusted; may come from the Kindle window
            title or user input).

    Returns:
        A filename-safe string, never empty.
    """
    sanitized = "".join(ch for ch in name if ord(ch) >= 0x20 and ch != "\x7f")
    sanitized = _PATH_SEPARATOR_CHARS.sub("_", sanitized)

    while ".." in sanitized:
        sanitized = sanitized.replace("..", "")

    sanitized = sanitized.strip()
    sanitized = sanitized[:_MAX_FILENAME_LENGTH]

    return sanitized if sanitized else "book"


def _default_ocr_choice() -> str:
    """Resolve --ocr's default lazily, via a fresh module-global lookup.

    A bare `default=default_ocr_engine_name` would bind the click.Option to
    the imported function object itself, permanently bypassing any later
    `monkeypatch.setattr("kindle2pdf.cli.default_ocr_engine_name", ...)`:
    rebinding a module attribute name does not affect an object reference
    Click already captured. Wrapping the call in a plain function forces
    Python to re-resolve the name from this module's globals every time
    Click calls this default, which is what lets tests patch it.
    """
    return default_ocr_engine_name()


@click.group()
def cli() -> None:
    """kindle2pdf: capture Kindle for Mac / Kindle for PC pages into a searchable PDF."""
    bootstrap_platform()


@cli.command()
@click.option(
    "--rect",
    required=True,
    callback=lambda ctx, param, value: parse_region(value),
    help='キャリブレーション対象領域 "x,y,width,height"（pt, グローバル座標）。',
)
@click.option(
    "--display",
    type=int,
    default=0,
    show_default=True,
    help="ディスプレイID。",
)
@click.option(
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=str(_DEFAULT_CONFIG_PATH),
    show_default=True,
    help="キャリブレーション設定ファイルの保存先。",
)
def calibrate(rect: ScreenRegion, display: int, config: Path) -> None:
    """Kindleウィンドウのキャプチャ領域をキャリブレーションする。

    Windowsでは run 実行時にウィンドウから領域を自動導出するため省略可能。
    calibrate は自動導出結果を上書きしたい場合（カスタム領域指定など）に使う。
    """
    store = ConfigStore(config)
    calibrator = Calibrator(store)
    try:
        calibrator.calibrate(rect, display=display)
    except InvalidRegionError as e:
        raise click.ClickException(f"不正な領域指定です: {e}") from e
    click.echo(f"キャリブレーションを保存しました: {config}")


@cli.command()
@click.option(
    "--mode",
    type=click.Choice([m.value for m in PageMode]),
    required=True,
    help="書籍の綴じ方向（vertical=右綴じ縦書き・次ページ=左矢印 / horizontal=左綴じ横書き・次ページ=右矢印）。OCR エンジン（vertical=縦書き専用エンジン: macOS=LiveText（Sonoma以降）・Windows=yomitoku / horizontal=横書き標準エンジン: macOS=Vision・Windows=winocr）と物理キー送り方向も自動決定する。",
)
@click.option(
    "--turn",
    "turn_method",
    type=click.Choice([t.value for t in TurnMethod]),
    default=TurnMethod.KEY.value,
    show_default=True,
    help="ページめくり方法。",
)
@click.option(
    "--turn-direction",
    type=click.Choice([d.value for d in TurnDirection]),
    default=TurnDirection.NEXT.value,
    show_default=True,
    help="ページめくり論理方向（next=読み進める / prev=読み戻す）。物理矢印キーは --mode が自動決定する。",
)
@click.option(
    "--click-point",
    default=None,
    callback=lambda ctx, param, value: parse_click_point(value)
    if value is not None
    else None,
    help='クリック位置 "x,y"（--turn click 使用時は必須）。',
)
@click.option("--title", default=None, help="書名（未指定時はKindleウィンドウタイトルから取得）。")
@click.option("--author", default=None, help="著者名。")
@click.option(
    "--output-dir",
    default="./output",
    show_default=True,
    help="PDF/チェックポイントの出力先ディレクトリ。",
)
@click.option(
    "--max-pages",
    type=click.IntRange(min=1),
    default=999,
    show_default=True,
    help="最大キャプチャページ数（安全弁）。",
)
@click.option(
    "--stop-after",
    type=click.IntRange(min=1),
    default=2,
    show_default=True,
    help="連続で同一ページが検出された場合に終了するまでの回数。",
)
@click.option(
    "--diff-threshold",
    type=click.FloatRange(0, 1),
    default=0.02,
    show_default=True,
    help="ページ差分判定のしきい値（0.0-1.0、タイル最大差分比率）。",
)
@click.option(
    "--ocr",
    type=click.Choice(["apple", "windows", "ndl"]),
    default=_default_ocr_choice,
    help=(
        "使用するOCRエンジン（apple=macOS Vision/LiveText、windows=winocr/yomitoku、"
        "ndl=NDLOCR-Lite外部CLI・macOS/Windows両対応）。"
        "既定値はOSにより自動選択（macOS→apple / Windows→windows）。"
    ),
)
@click.option(
    "--ocr-quality",
    type=click.Choice(["speed", "accuracy"]),
    default="speed",
    show_default=True,
    help=(
        "縦書きOCR(yomitoku)の速度/精度バランス。"
        "speed=約5秒/ページ(parseq-small)、accuracy=約40秒/ページ(旧既定モデル)。"
        "Windowsの縦書きでのみ有効、macOSでは無視される。"
    ),
)
@click.option(
    "--optimize/--no-optimize",
    default=True,
    show_default=True,
    help=(
        "画像最適化（JPEG圧縮）を行うかどうか。テキストは透明レイヤーで検索可能なため、"
        "表示画像はデフォルトでJPEG圧縮しPDFの肥大化を防ぐ。"
        "ロスレスPNGで保存したい場合は --no-optimize を指定する。"
    ),
)
@click.option(
    "--max-width",
    type=click.IntRange(min=1),
    default=None,
    help="最適化時の最大幅（px）。",
)
@click.option("--grayscale", is_flag=True, default=False, help="最適化時にグレースケール化する。")
@click.option(
    "--jpeg-quality",
    type=click.IntRange(1, 100),
    default=80,
    show_default=True,
    help="最適化時のJPEG品質（1-100）。",
)
@click.option(
    "--focus-timeout",
    type=click.FloatRange(min=0, min_open=True),
    default=60.0,
    show_default=True,
    help="Kindleウィンドウがフォアグラウンドに復帰するまで待つ最大秒数。超過すると中断する。",
)
@click.option(
    "--drop-last-page/--keep-last-page",
    default=True,
    show_default=True,
    help="書籍末尾の奥付ページをスキャン後に破棄する。奥付が無い書籍や部分スキャンでは --keep-last-page を指定する。",
)
@click.option(
    "--config",
    type=click.Path(dir_okay=False, path_type=Path),
    default=str(_DEFAULT_CONFIG_PATH),
    show_default=True,
    help=(
        "キャリブレーション設定ファイルの読み込み元。"
        "Windowsでは未設定でもウィンドウから領域を自動導出するため省略可能。"
    ),
)
def run(
    mode: str,
    turn_method: str,
    turn_direction: str,
    click_point: tuple[int, int] | None,
    title: str | None,
    author: str | None,
    output_dir: str,
    max_pages: int,
    stop_after: int,
    diff_threshold: float,
    ocr: str,
    ocr_quality: str,
    optimize: bool,
    max_width: int | None,
    grayscale: bool,
    jpeg_quality: int,
    focus_timeout: float,
    drop_last_page: bool,
    config: Path,
) -> None:
    """キャリブレーション済みのKindleウィンドウをキャプチャしてPDFを生成する。"""
    store = ConfigStore(config)
    # Not raised on immediately: a missing calibration is only fatal on
    # platforms without auto scan-region derivation (see auto_scan_region
    # below), so the raise/fallback decision waits until after the window is
    # created and activated.
    calibration = store.load_calibration()

    turn_method_enum = TurnMethod(turn_method)
    turn_direction_enum = TurnDirection(turn_direction)

    if turn_method_enum == TurnMethod.CLICK and click_point is None:
        raise click.ClickException(
            "--turn click を指定する場合は --click-point が必須です。"
        )

    try:
        window = create_window_controller()
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e

    # Build the OCR engine before touching the window (activate()), so an
    # unsupported --ocr/platform combination (e.g. --ocr apple on Windows)
    # fails fast with a clean error instead of after already stealing focus.
    try:
        ocr_engine = create_ocr_engine(ocr, PageMode(mode), quality=ocr_quality)
    except ValueError as e:
        raise click.ClickException(str(e)) from e

    try:
        window.activate()
    except (RuntimeError, subprocess.CalledProcessError) as e:
        raise click.ClickException(
            f"Kindleウィンドウのアクティブ化に失敗しました: {e}"
        ) from e

    # Region resolution comes after activate(): auto_scan_region reads the
    # window's *current* frame/DPI, so the window must already be restored/
    # visible (not minimized) for the derived geometry to be meaningful.
    if calibration is not None:
        region, _display = calibration
    else:
        try:
            region = auto_scan_region(window)
        except RuntimeError as e:
            raise click.ClickException(str(e)) from e

    resolved_title = title
    if resolved_title is None:
        resolved_title = window.get_window_title()
    if resolved_title is None:
        resolved_title = "book"

    sanitized_title = sanitize_filename(resolved_title)

    optimize_config = OptimizeConfig(
        enabled=optimize,
        max_width=max_width,
        grayscale=grayscale,
        jpeg_quality=jpeg_quality,
    )

    run_config = RunConfig(
        mode=PageMode(mode),
        turn_method=turn_method_enum,
        turn_direction=turn_direction_enum,
        click_point=click_point,
        title=sanitized_title,
        author=author,
        output_dir=output_dir,
        max_pages=max_pages,
        stop_after=stop_after,
        diff_threshold=diff_threshold,
        ocr=ocr,
        optimize=optimize_config,
        focus_timeout_seconds=focus_timeout,
        drop_last_page=drop_last_page,
    )

    output_dir_path = Path(output_dir)
    output_pdf = output_dir_path / f"{sanitized_title}.pdf"

    pdf_writer = PdfWriter(output_pdf, resume=output_pdf.exists())
    # Checkpoint is scoped by title (like the output PDF) so that processing a
    # second book into the same --output-dir does not inherit the first book's
    # resume state.
    checkpoint = Checkpoint(output_dir_path / f".{sanitized_title}.checkpoint.json")
    try:
        capturer = create_capturer()
    except RuntimeError as e:
        raise click.ClickException(str(e)) from e
    detector = PageDetector(threshold=diff_threshold)
    optimizer = ImageOptimizer()

    orchestrator = Orchestrator(
        capturer=capturer,
        detector=detector,
        ocr=ocr_engine,
        optimizer=optimizer,
        pdf=pdf_writer,
        window=window,
        checkpoint=checkpoint,
        region=region,
    )

    try:
        orchestrator.run(run_config)
    except (RuntimeError, subprocess.CalledProcessError, ValueError) as e:
        # Surface pipeline failures (Quartz capture failures, calibration stale,
        # zero pages, or subprocess exiting non-zero) as clean CLI errors rather
        # than raw tracebacks, matching the error style used elsewhere in this
        # command.
        raise click.ClickException(str(e)) from e
    finally:
        # Release the PDF document handle even if the run raised mid-way.
        pdf_writer.close()

    click.echo(f"完了しました: {output_pdf}")


@cli.command()
@click.argument(
    "input_path",
    metavar="INPUT",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="出力先PDFパス（省略時は入力ファイルを in-place で置き換える）。",
)
@click.option(
    "--jpeg-quality",
    type=click.IntRange(1, 100),
    default=80,
    show_default=True,
    help="再エンコード時のJPEG品質（1-100）。",
)
@click.option(
    "--grayscale/--no-grayscale",
    default=False,
    show_default=True,
    help="再エンコード時にグレースケール化する。",
)
@click.option(
    "--max-width",
    type=click.IntRange(min=1),
    default=None,
    help="再エンコード時の最大幅（px）。",
)
@click.option(
    "--recompress/--no-recompress",
    default=True,
    show_default=True,
    help="画像をJPEG再エンコードする（無効時はゴミ除去のみ）。",
)
def compact(
    input_path: Path,
    output: Path | None,
    jpeg_quality: int,
    grayscale: bool,
    max_width: int | None,
    recompress: bool,
) -> None:
    """既存のPDFをKindleから再取得せずに圧縮する（ゴミ除去 + 任意で画像再エンコード）。"""
    # PyMuPDF cannot save back onto a document's open path non-incrementally,
    # so --output must differ from input_path. In-place compaction uses a tmp
    # file + atomic replacement instead.
    if output is not None and input_path.resolve() == output.resolve():
        raise click.ClickException(
            "--output には入力と異なるパスを指定してください（in-place 圧縮は --output を省略してください）。"
        )

    original_size = input_path.stat().st_size

    in_place = output is None
    target: Path = (
        input_path.with_name(input_path.name + ".tmp") if output is None else output
    )

    optimize_config = OptimizeConfig(
        enabled=recompress,
        max_width=max_width,
        grayscale=grayscale,
        jpeg_quality=jpeg_quality,
    )

    try:
        compact_pdf(input_path, target, recompress, optimize_config)
    except Exception as e:
        # Surface unexpected compact_pdf failures (e.g., corrupted PDF, I/O errors,
        # PyMuPDF exceptions) as clean CLI errors rather than raw tracebacks,
        # matching the error handling pattern used in the run command.
        raise click.ClickException(f"PDF 圧縮に失敗しました: {e}") from e

    if in_place:
        os.replace(target, input_path)
        result_path = input_path
    else:
        result_path = target

    new_size = result_path.stat().st_size
    click.echo(
        f"{original_size / 1024 / 1024:.1f}MB -> {new_size / 1024 / 1024:.1f}MB"
    )
