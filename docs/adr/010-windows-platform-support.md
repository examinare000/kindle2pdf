# ADR-010: Windows (Kindle for PC) 対応のプラットフォーム分離アーキテクチャ

- ステータス: 採用済み
- 日付: 2026-07-12
- 影響: 新規追加（macOS 側の既存実装は無変更）

## 背景

kindle2pdf は元々 macOS 専用（Quartz ネイティブキャプチャ・AppleScript ウィンドウ制御・
Apple Vision/LiveText OCR）。ユーザーが Windows 11 + Kindle for PC 2.x（`Kindle.exe`、
通常の Win32 ウィンドウ・Qt/webview 製。UWP/Store 版ではない）でも使いたいという要求がある。

`orchestrator` / `models` / `page_detector` / `image_optimizer` / `pdf_writer` /
`checkpoint` / `config_store` / `calibrator` / `ocr/base` はすでにプラットフォーム中立
（依存注入済み）。macOS への結合は `screen_capturer.py` / `window_controller.py` /
`ocr/apple_vision.py` の 3 ファイル + `cli.py` の配線 + `pyproject.toml` の依存定義に
集中しており、この部分だけを差し替え可能にすれば Windows 対応が成立する。

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| モジュール配置: ファサード分岐（1 ファイル内で `if sys.platform` 分岐） | ファイル数が増えない | mac/win 両方の import が同一モジュールに同居し、他 OS で import 不可になる。テスト自体が OS 依存化する |
| モジュール配置: 兄弟モジュール + factory（採用） | `*_win.py` を独立ファイルに分離し、`platform_factory.py` が実行時に選択。各モジュールは自 OS 専用 import のみで完結し、純粋関数部分は他 OS でも import・テスト可能 | ファイル数増加。factory 自体のテストが別途必要 |
| Win32 バインディング: pywin32 | 高レベル API・実績豊富 | 追加の重量級依存。本用途（数関数の呼び出し）には過剰 |
| Win32 バインディング: ctypes（採用） | 標準ライブラリのみで完結。`import ctypes` 自体はどの OS でも可能なため、`ctypes.windll` 参照だけを関数内に隔離すれば純粋関数のテストは全 OS で走る | 構造体（`RECT`・`SendInput` 用 `INPUT` union 等）を手書きする必要 |
| キャプチャ: `ImageGrab`（Pillow） | 追加依存不要 | 負座標マルチモニタ（サブディスプレイがプライマリの左/上にある構成）でバグが知られている |
| キャプチャ: mss（採用） | 物理 px・仮想スクリーン座標を正しく扱う。`ScreenShot.bgra` は常にタイトパック（行パディングなし、実測確認済み: 幅 7px でも `len(bgra) == 7*3*4`） | win32 限定の追加依存（`sys_platform == 'win32'` マーカーで導入） |
| キャプチャ: DXGI Desktop Duplication | 高性能（GPU 直結） | COM 操作を伴う実装が複雑。本用途（数秒に 1 回のキャプチャ）にはオーバースペック |
| ウィンドウ矩形: `GetWindowRect` | シンプル・広く使われる | Windows 10/11 の DWM が付与するドロップシャドウ等の余白を含み、ユーザーが実際に見る枠と一致しない |
| ウィンドウ矩形: `DWMWA_EXTENDED_FRAME_BOUNDS`（採用） | ユーザーが視認する可視フレームと一致する | DWM 非対応・無効化環境では失敗しうる → `GetWindowRect` へのフォールバックで担保 |
| 前面化: `AttachThreadInput` | 確実性が高いとされる手法 | 呼び出し元と対象スレッドの入力キューを結合するという副作用の大きい手法。本用途には過剰 |
| 前面化: ALT キータップ（採用） | `SendInput` で ALT キーを down/up するだけで Windows の foreground lock 制限を回避できる。副作用が小さい | 一部環境で効かない可能性がある（実機検証対象） |

## 決定

**兄弟モジュール + `platform_factory.py` による実行時振り分け**を採用する。
Win32 バインディングは **ctypes のみ**（pywin32 不採用）。キャプチャは **mss**。
ウィンドウ矩形は **`DWMWA_EXTENDED_FRAME_BOUNDS`**（失敗時 `GetWindowRect` フォールバック）。
前面化は **ALT キータップ + `SetForegroundWindow`**。

### 実装上の分離戦略（ADR-007 と同じ節立て）

1. **純粋関数**（値ベースで単体テスト可能、mac/win 共有含む）:
   - `window_utils.clean_window_title(raw, suffixes)` / `derive_park_point(region, frame)`
     （`window_controller.py` から抽出し、両 OS 実装が共有）
   - `ocr/reading_order.sort_reading_order(words, mode)`
     （`ocr/apple_vision.py` から抽出し、winocr/yomitoku とも共有）
   - `screen_capturer_win.bgra_bytes_to_rgb_image(raw, width, height)` /
     `validate_region_in_bounds(region, virtual_bounds)`
   - `window_controller_win.key_codes_for(direction, mode)` / `matches_kindle_process(image_path, exe_names)`
   - `ocr/windows_ocr.winocr_lines_to_words(raw)` / `yomitoku_items_to_words(items)`

2. **glue 関数**（テスト時 monkeypatch / フェイクモジュール注入の対象）:
   - `screen_capturer_win`: `virtual_screen_bounds()` / `grab_region(region)`
   - `window_controller_win`: `enumerate_top_level_windows()` / `get_process_image_path(pid)` /
     `get_foreground_window_pid()` / `get_window_text(hwnd)` / `get_extended_frame(hwnd)` /
     `is_window_valid(hwnd)` / `bring_to_foreground(hwnd)` / `send_key(vk, scan)` /
     `send_click(x, y)` / `set_cursor_pos(x, y)`
   - `ocr/windows_ocr`: `_recognize_winocr_raw(image, language)` / `_recognize_yomitoku_raw(image)`
   - `platform_factory`: `_set_process_dpi_awareness_context(value)` / `_set_process_dpi_awareness(value)`

3. **具象クラス**（各 OS 専用実装、mac 版と同一のダックタイプ公開面）:
   - `WindowsScreenCapturer.capture(region)`
   - `WindowsWindowController`（`activate` / `is_frontmost` / `ensure_frontmost` /
     `get_window_frame` / `get_window_title` / `park_cursor` / `turn_page`）
   - `WindowsOcrEngine.recognize(image, mode)`

4. **`platform_factory.py`**: `bootstrap_platform()` / `create_capturer()` /
   `create_window_controller()` / `create_ocr_engine(name, mode)` / `default_ocr_engine_name()`。
   プラットフォーム固有 import はすべて関数内で遅延実行し、モジュール自体はどの OS でも
   import 可能に保つ（ADR-007 の glue 分離思想を factory 層にも適用）。

## 理由

- **テスト容易性**: 純粋関数は値ベースで即時テスト可能かつ全 OS で実行できる。glue は
  monkeypatch、または `ocrmac` フェイクと同じ手法（`sys.modules` へのフェイクモジュール注入）
  で OS 非依存にテストする。
- **移植性**: mac 固有コードは**無変更**（純粋関数の抽出 + re-export のみ）。既存 import
  文・既存テストはすべてそのまま動作する。
- **対称性**: Windows 側実装も mac 版と同じ公開面（`activate` / `is_frontmost` / ...）を持つため、
  `Orchestrator` は自身が darwin 版・win32 版のどちらを注入されたか一切知る必要がない。

## 結果（影響）

### 座標系

Windows 側はすべて**物理 px・仮想スクリーン座標**で統一する（macOS の pt/backing_scale の
概念は存在しない）。**Per-Monitor-V2 DPI awareness が必須**で、`bootstrap_platform()` が
CLI エントリ（`cli()` グループ）で一度だけ設定する。未設定のままだと GetWindowRect 等が
DPI 仮想化後の論理値を返し、キャプチャ領域・ウィンドウ矩形・`SetCursorPos` の基準がずれる。

### キャリブレーション運用

キャリブレーション設定ファイルのパス（`~/.config/kindle2pdf/calibration.json`）は OS 間で
共通のまま維持するが、値そのものは**マシン・OS ごとに個別取得し直す前提**（mac 用に取得した
値を Windows へ、あるいはその逆に流用することはできない）。同一ユーザーが mac と Windows の
両方で使う場合は、各マシン・各 OS で `calibrate` を個別に実行する運用とする。

### mac 側コードへの影響

`screen_capturer.py` / `window_controller.py` / `ocr/apple_vision.py` の実装ロジックは
1 行も変更していない。抽出された純粋関数は `window_utils.py` / `ocr/reading_order.py` へ
移動し、元モジュールは re-export のみを保持する（既存 import 文・既存テストは変更なしで
そのまま動作）。

### 依存

`pyproject.toml` に `sys_platform` マーカーで分岐: mac 依存（`ocrmac` /
`pyobjc-framework-cocoa` / `pyobjc-framework-quartz`）は `darwin` のみ、Windows 依存
（`mss` / `winocr`）は `win32` のみ、`yomitoku` は optional extra `vertical-win`
（詳細は ADR-011）。

## 例外

- ALT タップによる前面化の実効性・DWM 拡張フレーム境界の実測一致は実機検証対象
  （feature spec チェックリスト参照）。
- Windows 側の実機（Kindle for PC 2.7.1・150% スケーリング環境等）での座標一致検証は未実施。

## 参考資料

- ADR-011（Windows OCR エンジンの横書き/縦書き分割）
- ADR-007（macOS ネイティブキャプチャ、境界分離戦略の先例）
- ADR-008（フォーカス管理、前面化ロジックの先例）
- `docs/design/architecture.md` / `docs/design/modules.md`
