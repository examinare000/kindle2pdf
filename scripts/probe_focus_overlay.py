"""実機プローブ: フォーカス喪失・オーバーレイとページ送りの関係を検証する。

feature/focus-guard の実装前検証（1スクリプト完結）。検証項目:
  (a) シークバー/ツールバー表示中に矢印キーのページ送りが阻害されるか
  (b) カーソル退避（CGWarpMouseCursorPosition / CGEventPost）でオーバーレイが
      消えるか、静止によるオートハイドがあるか
  (c) フォーカス喪失→activate でキー送達が回復するか、frontmost の実プロセス名、
      osascript 1回の実測レイテンシ

読書位置は開始時にページ画像シグネチャ（差分比較）で記録し、ページを送った
回数だけ逆方向に送って復元する。終了時にシグネチャ一致を確認できなければ警告。

実行: uv run python scripts/probe_focus_overlay.py [--mode horizontal|vertical]
前提: Kindle for Mac で書籍を開いておくこと・キャリブレーション済みであること。
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from AppKit import NSWorkspace
from Quartz import (
    CGEventCreateMouseEvent,
    CGEventPost,
    CGWarpMouseCursorPosition,
    kCGEventMouseMoved,
    kCGHIDEventTap,
    kCGMouseButtonLeft,
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kindle2pdf.models import PageMode, ScreenRegion, TurnDirection  # noqa: E402
from kindle2pdf.page_detector import PageDetector  # noqa: E402
from kindle2pdf.screen_capturer import ScreenCapturer  # noqa: E402
from kindle2pdf.window_controller import WindowController, key_code_for  # noqa: E402

# オーバーレイ（シークバー等）は領域の一部にしか出ないため、ページ全体の
# 差分より一桁小さいしきい値で「見た目が変わった」を判定する。
OVERLAY_DIFF_THRESHOLD = 0.003
PAGE_DIFF_THRESHOLD = 0.02


def load_region() -> ScreenRegion:
    config = json.loads(
        (Path.home() / ".config/kindle2pdf/calibration.json").read_text()
    )
    r = config["region"]
    return ScreenRegion(x=r["x"], y=r["y"], width=r["width"], height=r["height"])


def frontmost_process_name() -> tuple[str | None, float]:
    """最前面プロセス名とその取得レイテンシ(秒)を返す。"""
    t0 = time.perf_counter()
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to get name of first '
                "application process whose frontmost is true",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        name = result.stdout.strip() or None
    except (subprocess.CalledProcessError, OSError):
        name = None
    return name, time.perf_counter() - t0


def move_cursor_eventpost(x: float, y: float) -> None:
    event = CGEventCreateMouseEvent(None, kCGEventMouseMoved, (x, y), kCGMouseButtonLeft)
    CGEventPost(kCGHIDEventTap, event)


def move_cursor_warp(x: float, y: float) -> None:
    CGWarpMouseCursorPosition((x, y))


def benchmark_only() -> None:
    """ベンチマーク計測のみを実行。ページ送り・カーソル移動・フォーカス切替は行わない。"""
    window = WindowController()
    findings: dict[str, object] = {}

    # --- 前提確認 ---
    window.activate()
    time.sleep(0.7)
    title = window.get_window_title()
    print(f"[前提] ウィンドウタイトル: {title!r}", file=sys.stderr)
    # bench-only では title 取得失敗時も続行（タイトルは必須ではない）

    # --- osascript frontmost 照会レイテンシ (5回) ---
    osascript_latencies = []
    for _ in range(5):
        _, lat = frontmost_process_name()
        osascript_latencies.append(lat)
    findings["osascript_frontmost_latency_ms"] = [round(t * 1000, 2) for t in osascript_latencies]

    # --- NSWorkspace frontmost 照会レイテンシ (ウォームアップ1回 + 10回) ---
    # ウォームアップ
    _ = NSWorkspace.sharedWorkspace().frontmostApplication()
    time.sleep(0.1)

    nsworkspace_latencies = []
    for _ in range(10):
        t0 = time.perf_counter()
        _ = NSWorkspace.sharedWorkspace().frontmostApplication()
        t1 = time.perf_counter()
        nsworkspace_latencies.append(t1 - t0)

    findings["nsworkspace_frontmost_latency_ms"] = [
        round(t * 1000, 2) for t in nsworkspace_latencies
    ]

    # --- 結果を JSON 出力 ---
    print(json.dumps(findings, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["horizontal", "vertical"], default="horizontal")
    parser.add_argument(
        "--bench-only",
        action="store_true",
        help="ベンチマーク計測のみを実行（ページ送り・カーソル移動・フォーカス切替は行わない）",
    )
    args = parser.parse_args()

    if args.bench_only:
        benchmark_only()
        return

    mode = PageMode(args.mode)

    region = load_region()
    capturer = ScreenCapturer()
    detector = PageDetector()
    window = WindowController()
    findings: dict[str, object] = {}
    turns_forward = 0  # 復元用: 前送りの累計

    center = (region.x + region.width / 2, region.y + region.height / 2)
    park = (region.x + region.width + 60, region.y - 60)  # ウィンドウ右上の外側

    def cap():
        return capturer.capture(region)

    def diff(a, b) -> float:
        return detector.difference_ratio(a, b)

    def send_key(direction: TurnDirection) -> None:
        subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to key code '
                f"{key_code_for(direction, mode)}",
            ],
            check=True,
        )

    # --- 前提確認 ---
    window.activate()
    time.sleep(0.7)
    title = window.get_window_title()
    print(f"[前提] ウィンドウタイトル: {title!r}")
    if not title:
        print("中止: Kindle のウィンドウタイトルが取得できません。書籍を開いてください。")
        sys.exit(1)

    names, latencies = [], []
    for _ in range(5):
        name, lat = frontmost_process_name()
        names.append(name)
        latencies.append(lat)
    findings["frontmost_name_when_kindle_active"] = names
    findings["frontmost_query_latency_ms"] = [round(t * 1000) for t in latencies]

    # --- ベースライン（カーソル退避状態のクリーンなページ） ---
    move_cursor_warp(*park)
    time.sleep(2.0)
    baseline = cap()  # 位置復元のシグネチャを兼ねる

    # --- (a) オーバーレイ表示中のキー送り ---
    move_cursor_eventpost(*center)
    time.sleep(1.0)
    with_cursor = cap()
    findings["overlay_diff_when_cursor_on_page"] = round(diff(baseline, with_cursor), 5)
    findings["overlay_visible"] = diff(baseline, with_cursor) > OVERLAY_DIFF_THRESHOLD

    send_key(TurnDirection.NEXT)
    time.sleep(1.2)
    after_key = cap()
    turned = diff(with_cursor, after_key) > PAGE_DIFF_THRESHOLD
    findings["page_turned_with_overlay"] = turned
    findings["turn_diff_with_overlay"] = round(diff(with_cursor, after_key), 5)
    if turned:
        turns_forward += 1

    # --- (b) カーソル退避方式の比較 ---
    # b-1: warp（イベント非生成）で退避してオーバーレイが消えるか
    move_cursor_eventpost(*center)
    time.sleep(1.0)
    move_cursor_warp(*park)
    time.sleep(2.0)
    after_warp = cap()
    # 現在のページのクリーン状態と比較したいので、いったんこのページの
    # 「カーソル載せ→退避」の前後で判定する（baseline はページが進んで
    # いる可能性があるため使わない）
    move_cursor_eventpost(*center)
    time.sleep(1.0)
    overlay_again = cap()
    findings["overlay_reappear_diff"] = round(diff(after_warp, overlay_again), 5)
    move_cursor_eventpost(*park)
    time.sleep(2.0)
    after_eventpost = cap()
    findings["parking_warp_clears_overlay"] = (
        diff(after_warp, overlay_again) > OVERLAY_DIFF_THRESHOLD
    )
    findings["parking_eventpost_clears_overlay"] = (
        diff(after_eventpost, overlay_again) > OVERLAY_DIFF_THRESHOLD
    )
    # b-3: ウィンドウ上で静止した場合のオートハイド
    move_cursor_eventpost(*center)
    time.sleep(4.0)
    after_idle = cap()
    findings["overlay_autohides_when_idle"] = (
        diff(after_idle, after_eventpost) < OVERLAY_DIFF_THRESHOLD
    )
    findings["idle_diff"] = round(diff(after_idle, after_eventpost), 5)
    move_cursor_warp(*park)
    time.sleep(1.5)

    # --- (c) フォーカス喪失→回復 ---
    subprocess.run(
        ["osascript", "-e", 'tell application "Finder" to activate'], check=True
    )
    time.sleep(0.8)
    name_lost, _ = frontmost_process_name()
    findings["frontmost_after_finder_activate"] = name_lost

    before_lost = cap()
    send_key(TurnDirection.NEXT)  # Finder に送られるはず（無害な矢印キー）
    time.sleep(1.2)
    after_lost = cap()
    findings["page_turned_while_unfocused"] = (
        diff(before_lost, after_lost) > PAGE_DIFF_THRESHOLD
    )
    if findings["page_turned_while_unfocused"]:
        turns_forward += 1

    window.activate()
    time.sleep(0.8)
    name_back, _ = frontmost_process_name()
    findings["frontmost_after_reactivate"] = name_back

    before_rec = cap()
    send_key(TurnDirection.NEXT)
    time.sleep(1.2)
    after_rec = cap()
    findings["page_turn_recovered_after_activate"] = (
        diff(before_rec, after_rec) > PAGE_DIFF_THRESHOLD
    )
    if findings["page_turn_recovered_after_activate"]:
        turns_forward += 1

    # --- 位置復元 ---
    for _ in range(turns_forward):
        send_key(TurnDirection.PREV)
        time.sleep(0.8)
    move_cursor_warp(*park)
    time.sleep(1.5)
    final = cap()
    restore_diff = diff(baseline, final)
    findings["position_restored"] = restore_diff < PAGE_DIFF_THRESHOLD
    findings["restore_diff"] = round(restore_diff, 5)
    if not findings["position_restored"]:
        print("警告: 読書位置の復元を確認できませんでした。手動で位置を確認してください。")

    print(json.dumps(findings, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
