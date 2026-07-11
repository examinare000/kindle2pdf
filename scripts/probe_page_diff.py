"""実機プローブ: ページ差分メトリクス（旧・新）の実測比較と閾値検証。

タイル最大差分メトリクス（ADR-009）の実装前・後での差分値を並記比較し、
閾値 0.02 での判定結果の違いを可視化。終端誤検出の改善を検証する。

検証項目:
  (a) 複数ページ送信で旧メトリクス vs 新メトリクスの差分値を並記出力
  (b) 各ページで同一ページかどうかを両メトリクスで判定、閾値 0.02 との比較
  (c) 静止再キャプチャで差分値が ~0.0 になることを確認（異常検出）
  (d) 終了後に逆方向へページを戻しつつ開始ページ画像と内容照合して読書位置を復元

1スクリプト完結。src の PageDetector を import して新メトリクスを使い、
旧メトリクスはスクリプト内で自前実装。

実行: uv run python scripts/probe_page_diff.py [--turns N] [--mode horizontal|vertical]
前提: Kindle for Mac で書籍を開いておくこと・キャリブレーション済みであること。
"""

import argparse
import json
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kindle2pdf.models import (  # noqa: E402
    PageMode,
    ScreenRegion,
    TurnDirection,
    TurnMethod,
)
from kindle2pdf.page_detector import PageDetector  # noqa: E402
from kindle2pdf.screen_capturer import ScreenCapturer  # noqa: E402
from kindle2pdf.window_controller import WindowController  # noqa: E402


def load_region() -> ScreenRegion:
    """キャリブレーション JSON から ScreenRegion を読み込む。"""
    config = json.loads(
        (Path.home() / ".config/kindle2pdf/calibration.json").read_text()
    )
    r = config["region"]
    return ScreenRegion(x=r["x"], y=r["y"], width=r["width"], height=r["height"])


def old_difference_ratio(a: Image.Image, b: Image.Image) -> float:
    """旧メトリクス: 64x64 グレースケール縮小の全画素平均差分 / 255。

    Note: Uses deprecated getdata() API intentionally to faithfully reproduce
    the old metric for comparison with the new tile-based metric (ADR-009).
    """
    gray_a = a.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    gray_b = b.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    diff = ImageChops.difference(gray_a, gray_b)
    # Intentional use of deprecated getdata() to reproduce old metric faithfully
    data = diff.getdata()
    return sum(data) / (255.0 * len(data)) if len(data) > 0 else 0.0


def capture_with_descriptor(
    capturer: ScreenCapturer, region: ScreenRegion, label: str = ""
) -> tuple[Image.Image, float]:
    """キャプチャして取得時刻を返す。"""
    timestamp = time.time()
    image = capturer.capture(region)
    print(f"  {label} キャプチャ完了 (t={timestamp:.3f})")
    return image, timestamp


def restore_reading_position(
    capturer: ScreenCapturer,
    region: ScreenRegion,
    window: WindowController,
    start_image: Image.Image,
    detector: PageDetector,
    mode: PageMode,
    max_attempts: int,
) -> bool:
    """Restore reading position by reversing page turns using content-based matching.

    Sends pages backward one by one, capturing after each send, and compares
    each new capture against the start_image using the PageDetector's new metric.
    Stops when the current frame matches the start image (is_same_page).

    Args:
        capturer: ScreenCapturer instance.
        region: Screen region to capture.
        window: WindowController instance.
        start_image: Reference image from the start position.
        detector: PageDetector with threshold 0.02.
        mode: PageMode (horizontal/vertical).
        max_attempts: Maximum number of reverse turns to attempt.

    Returns:
        True if restoration succeeded (reached start page), False if max attempts exceeded.
    """
    reverse_direction = TurnDirection.PREV
    print(f"■ 読書位置復帰（内容ベース照合、最大 {max_attempts} 回試行）")

    for attempt in range(max_attempts):
        print(f"逆送信 {attempt+1}/{max_attempts}...")

        # 逆方向へ1ページ送信
        window.turn_page(
            method=TurnMethod.KEY, direction=reverse_direction, mode=mode, click_point=None
        )
        time.sleep(0.8)

        # キャプチャ
        current_image, _ = capture_with_descriptor(capturer, region, "復帰確認中")

        # 開始ページ画像と照合
        ratio = detector.difference_ratio(start_image, current_image)
        is_restored = detector.is_same_page(start_image, current_image)

        print(
            f"  新メトリクス: {ratio:.6f} → "
            f"{'✓ 復帰完了' if is_restored else '未復帰 (閾値以上)'}"
        )

        if is_restored:
            return True

    # 最大試行回数超過
    print()
    print("⚠️  警告: 自動復元失敗")
    print("理由: 最大試行回数を超過しました（先頭または末尾でピン留めの可能性）")
    print("対応: Kindle の読書位置を手動で確認してください")
    return False


def main():
    parser = argparse.ArgumentParser(
        description="ページ差分メトリクス（旧・新）の実機比較プローブ"
    )
    parser.add_argument(
        "--turns",
        type=int,
        default=5,
        help="ページ送信回数（既定 5）",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=["horizontal", "vertical"],
        default="horizontal",
        help="書籍の綴じ方向（既定 horizontal）",
    )
    args = parser.parse_args()

    turns = args.turns
    mode = PageMode.VERTICAL if args.mode == "vertical" else PageMode.HORIZONTAL

    # 初期化
    region = load_region()
    capturer = ScreenCapturer()
    window = WindowController(process_name="Kindle")
    detector = PageDetector(threshold=0.02)  # 新メトリクス
    direction = TurnDirection.NEXT

    print("=== ページ差分メトリクス比較プローブ ===")
    print(f"ページ送信回数: {turns}")
    print(f"書籍綴じ方向: {args.mode}")
    print(f"キャリブレーション領域: x={region.x}, y={region.y}, "
          f"w={region.width}, h={region.height}")
    print()

    # キー送達のため Kindle を最前面化しカーソルを退避（probe_focus_overlay と同じ作法）
    print("■ Kindle をアクティブ化")
    window.activate()
    time.sleep(0.7)
    window.park_cursor(region)
    print()

    # 初期位置をキャプチャ・シグネチャ記録
    print("■ 初期位置キャプチャ")
    start_image, start_time = capture_with_descriptor(capturer, region, "開始")
    print()

    # ページ送信ループ（try/finally で例外発生時も復元処理を実行）
    print("■ ページ送信ループ")
    images = [start_image]
    timestamps = [start_time]

    try:
        for i in range(turns):
            print(f"\n--- 送信 {i+1}/{turns} ---")

            # 次ページへ送信
            print("ページ送信中...")
            window.turn_page(
                method=TurnMethod.KEY, direction=direction, mode=mode, click_point=None
            )

            # ページめくりアニメーションの完了を待ってからキャプチャ
            time.sleep(0.8)
            image, t = capture_with_descriptor(capturer, region, "送信後")
            images.append(image)
            timestamps.append(t)

            # 旧・新メトリクス並記比較
            prev_image = images[-2]
            curr_image = images[-1]

            old_ratio = old_difference_ratio(prev_image, curr_image)
            new_ratio = detector.difference_ratio(prev_image, curr_image)

            old_same = old_ratio < 0.02
            new_same = new_ratio < 0.02

            print(f"  旧メトリクス: {old_ratio:.6f} → {'同一' if old_same else '異なる'}")
            print(f"  新メトリクス: {new_ratio:.6f} → {'同一' if new_same else '異なる'}")
            print(f"  判定一致: {'Yes' if old_same == new_same else '⚠️  不一致'}")

            # 静止再キャプチャで安定性確認
            print("  静止再キャプチャ中...")
            time.sleep(0.5)
            still_image, _ = capture_with_descriptor(capturer, region, "静止")
            still_old = old_difference_ratio(curr_image, still_image)
            still_new = detector.difference_ratio(curr_image, still_image)
            print(f"    旧: {still_old:.6f}, 新: {still_new:.6f} "
                  f"({'✓ OK' if still_old < 0.001 and still_new < 0.001 else '⚠️  不安定'})")
            print()

    finally:
        # 計測ループ内で例外発生しても必ず復元処理を実行
        try:
            max_restore_attempts = turns + 3
            restore_reading_position(
                capturer, region, window, start_image, detector, mode, max_restore_attempts
            )
        except Exception as e:
            print(f"⚠️  復元処理中に例外が発生: {e}")
            print("Kindle の読書位置を手動で確認してください")

    print()
    print("=== プローブ完了 ===")


if __name__ == "__main__":
    main()
