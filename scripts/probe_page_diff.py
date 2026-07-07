"""実機プローブ: ページ差分メトリクス（旧・新）の実測比較と閾値検証。

タイル最大差分メトリクス（ADR-009）の実装前・後での差分値を並記比較し、
閾値 0.02 での判定結果の違いを可視化。終端誤検出の改善を検証する。

検証項目:
  (a) 複数ページ送信で旧メトリクス vs 新メトリクスの差分値を並記出力
  (b) 各ページで同一ページかどうかを両メトリクスで判定、閾値 0.02 との比較
  (c) 静止再キャプチャで差分値が ~0.0 になることを確認（異常検出）
  (d) 終了後に逆方向に同回数ページ送りして読書位置を復元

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
    """旧メトリクス: 64x64 グレースケール縮小の全画素平均差分 / 255。"""
    gray_a = a.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    gray_b = b.convert("L").resize((64, 64), Image.Resampling.LANCZOS)
    diff = ImageChops.difference(gray_a, gray_b)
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

    # 初期位置をキャプチャ・シグネチャ記録
    print("■ 初期位置キャプチャ")
    start_image, start_time = capture_with_descriptor(capturer, region, "開始")
    print()

    # ページ送信ループ
    print("■ ページ送信ループ")
    images = [start_image]
    timestamps = [start_time]

    for i in range(turns):
        print(f"\n--- 送信 {i+1}/{turns} ---")

        # 次ページへ送信
        print("ページ送信中...")
        window.turn_page(
            method=TurnMethod.KEY, direction=direction, mode=mode, click_point=None
        )

        # キャプチャ（フレーム確定）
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

    # 逆方向復帰
    print(f"■ 読書位置復帰（逆方向 {turns} 回）")
    reverse_direction = (
        TurnDirection.PREV if direction == TurnDirection.NEXT else TurnDirection.NEXT
    )
    for i in range(turns):
        print(f"逆送信 {i+1}/{turns}...")
        window.turn_page(
            method=TurnMethod.KEY, direction=reverse_direction, mode=mode, click_point=None
        )
        time.sleep(0.3)

    # 復帰確認
    print()
    print("■ 復帰確認")
    final_image, _ = capture_with_descriptor(capturer, region, "最終")
    restore_old = old_difference_ratio(start_image, final_image)
    restore_new = detector.difference_ratio(start_image, final_image)
    print("開始位置との差分:")
    print(f"  旧メトリクス: {restore_old:.6f}")
    print(f"  新メトリクス: {restore_new:.6f}")
    if restore_old < 0.05 and restore_new < 0.05:
        print("  ✓ 復帰成功")
    else:
        print("  ⚠️  復帰失敗の可能性。Kindle の読書位置を確認してください")

    print()
    print("=== プローブ完了 ===")


if __name__ == "__main__":
    main()
