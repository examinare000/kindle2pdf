"""比較ツール: AppleVisionEngine と NdlOcrEngine の認識結果・処理時間を並記する。

指定ディレクトリ内の画像ファイルそれぞれに対し、利用可能な各OCRエンジンで
recognize() を実行し、full_text と処理時間(秒)をプレーンテキストで標準出力
へ出す。片方のエンジンが使えない環境（NDLOCR-Lite未導入、pre-Sonoma で
LiveTextなし等）でも他方だけで比較を継続できるよう、あるエンジンが最初に
失敗した時点でそのエンジンをスキップ対象にし、以降の画像では試行しない
（エラーは握りつぶさず都度メッセージを表示する）。

実行: uv run python scripts/compare_ocr.py <画像ディレクトリ> --mode vertical|horizontal
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from PIL import Image  # noqa: E402

from kindle2pdf.models import PageMode  # noqa: E402
from kindle2pdf.ocr.apple_vision import AppleVisionEngine  # noqa: E402
from kindle2pdf.ocr.base import OcrEngine  # noqa: E402
from kindle2pdf.ocr.ndl import NdlOcrEngine  # noqa: E402

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def _build_engines() -> dict[str, OcrEngine]:
    """Construct every candidate engine.

    Both engines' constructors are cheap (they only store config, no I/O),
    so construction itself cannot fail here; the real availability check
    (ocrmac import, NDLOCR-Lite CLI presence) only happens inside
    recognize(), which the main loop below handles per-image.
    """
    return {"apple": AppleVisionEngine(), "ndl": NdlOcrEngine()}


def _iter_images(directory: Path) -> list[Path]:
    """Return image files directly under `directory`, sorted for stable output order."""
    return sorted(p for p in directory.iterdir() if p.suffix.lower() in _IMAGE_SUFFIXES)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AppleVisionEngine と NdlOcrEngine の認識結果・処理時間を比較する。"
    )
    parser.add_argument("image_dir", type=Path, help="画像ファイルが入ったディレクトリ")
    parser.add_argument(
        "--mode", choices=["vertical", "horizontal"], default="horizontal", help="ページ方向。"
    )
    args = parser.parse_args()

    mode = PageMode(args.mode)
    engines = _build_engines()

    images = _iter_images(args.image_dir)
    if not images:
        print(f"画像が見つかりません: {args.image_dir}", file=sys.stderr)
        sys.exit(1)

    for image_path in images:
        print(f"=== {image_path.name} ===")
        image = Image.open(image_path)

        for name in list(engines.keys()):
            engine = engines[name]
            start = time.perf_counter()
            try:
                result = engine.recognize(image, mode)
            except Exception as e:  # noqa: BLE001 -- best-effort comparison tool: any engine failure must not abort the run
                elapsed = time.perf_counter() - start
                print(f"--- {name} ({elapsed:.2f}s) ---")
                print(f"[skip] {name}: 実行に失敗したため以降スキップします: {e}")
                del engines[name]
                continue

            elapsed = time.perf_counter() - start
            print(f"--- {name} ({elapsed:.2f}s) ---")
            print(result.full_text)

        print()

        if not engines:
            print("利用可能なOCRエンジンがなくなりました。中止します。", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
