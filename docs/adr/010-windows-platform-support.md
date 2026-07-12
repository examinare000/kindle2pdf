# ADR-010: Windows (Kindle for PC) 対応のプラットフォーム分離アーキテクチャ

- ステータス: 採用済み
- 日付: 2026-07-12
- 影響: 新規追加（macOS 側の既存実装は無変更）

## 背景

kindle2pdf は元々 macOS 専用（Quartz ネイティブキャプチャ・AppleScript ウィンドウ制御・
Apple Vision/LiveText OCR）。ユーザーが Windows 11 + Kindle for PC（レガシー版 2.x、および
Microsoft Store 版 "Amazon Kindle: Reading App"）でも使いたいという要求がある。検討当初は
Store 版が UWP/`ApplicationFrameHost` にホストされる可能性を考慮していたが、実機検証の結果
（後述「実機検証結果」節）、**両バージョンとも `Kindle.exe` が直接所有する通常の Win32
トップレベルウィンドウ**であることが確認された。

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
| 前面化: `AttachThreadInput`（採用、2026-07-12 実機検証を経て変更） | 前面スレッドの入力キューに一時的にアタッチすることで `SetForegroundWindow` を確実に効かせられる。Microsoft Store 版 Kindle アプリに対し 3/3 で前面化成功を実機確認 | 呼び出し元と対象スレッドの入力キューを結合する副作用のある手法（アタッチは try/finally で必ずデタッチする実装で緩和） |
| 前面化: ALT キータップ（当初採用 → 実機検証で不採用に変更） | `SendInput` で ALT キーを down/up するだけで Windows の foreground lock 制限を回避できる。副作用が小さい | **2026-07-12 の実機検証で不採用が確定**: Windows 11 では別プロセスが前面にある状態からの奪取に効果がないことを再現（Notepad 前面時に `ensure_frontmost()` が `False` のまま復帰しない） |

## 決定

**兄弟モジュール + `platform_factory.py` による実行時振り分け**を採用する。
Win32 バインディングは **ctypes のみ**（pywin32 不採用）。キャプチャは **mss**。
ウィンドウ矩形は **`DWMWA_EXTENDED_FRAME_BOUNDS`**（失敗時 `GetWindowRect` フォールバック）。
前面化は当初 **ALT キータップ + `SetForegroundWindow`** を採用したが、2026-07-12 の実機検証で
Windows 11 上では別プロセスの前面ウィンドウに対して効果がないことが判明したため、
**`AttachThreadInput` + `SetForegroundWindow`** に変更した（詳細は「実機検証結果」節）。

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

## 実機検証結果（2026-07-12）

Microsoft Store 版 "Amazon Kindle: Reading App" v1.0.18632
（パッケージファミリ `AMZNKindle.AmazonKindleReadingApp_m1sc522ngdk36`）およびレガシー版
Kindle for PC 2.7.1 に対し、実機検証を実施した。

### プロセス検出（exe 名）

Store 版でもプロセス名は変わらず **`Kindle.exe`**
（実パス例: `C:\Program Files\WindowsApps\AMZNKindle.AmazonKindleReadingApp_1.0.18632.0_x86__m1sc522ngdk36\KatxopoApp\Kindle.exe`）。
既定の `exe_names=("kindle.exe",)` のまま両バージョンを検出できることを確認した。

### ウィンドウホスティング形態

上記「背景」節のとおり、レガシー版・Store 版ともに `Kindle.exe` が直接所有する通常の Win32
トップレベルウィンドウであり、`ApplicationFrameHost` の子ウィンドウ探索は不要。
`enumerate_top_level_windows` + `get_extended_frame`（DWM）+ mss キャプチャがそのまま両
バージョンに機能する。同一プロセスが可視トップレベルウィンドウを 2 つ持つ場合があるが、
実際のリーダーウィンドウはタイトルが空でない方であり、既存の「タイトルを持つ方を優先」する
ロジックがそのまま機能する。

### ウィンドウタイトル

Store 版のウィンドウタイトルは、ライブラリ画面・リーダー画面を問わず**常に文字列 "Kindle"
固定**（アカウント名も書名も含まれない）。したがって `get_window_title()` は "Kindle" を
返すのみでファイル名としては無意味であり、**Windows では `--title` の明示指定が事実上必須**
となる（レガシー版 2.7.1 は「<氏名>さんの Kindle for PC」形式だった点と異なる）。
`title_suffixes` の寛容な照合ロジックは非一致時に "Kindle" をそのまま素通しするため、
実害はない（`window_controller_win.py` のクラス docstring 参照）。

### 前面化（フォーカス奪取）

ALT タップ方式は Windows 11 上で実際に失敗することを確認した（Notepad を前面にした状態から
`ensure_frontmost()` が `False` のまま復帰しない事象を再現）。`AttachThreadInput` ベースの
実装（本 ADR の「決定」節で採用変更済み）は Microsoft Store 版 Kindle アプリに対し 3/3 で
前面化に成功した。

### キャプチャ・DPI

100% スケーリング環境で、mss によるキャプチャは DWM の可視フレームと画素単位で一致
（1441x1080）。Per-Monitor-V2 DPI awareness ブートストラップは問題なく機能した。

### ページ送り

- **CLICK は無条件で機能する**。右綴じ縦書き本では、本文左端付近のクリックが「次ページ」
  として機能する。
- **KEY（矢印キー）はリーダーのコンテンツペインがキーボードフォーカスを持っている場合のみ
  機能する**。書籍を開いた直後、コンテンツ内で一度もクリックしていない状態では矢印キーは
  無視される。コンテンツペイン内で一度クリックするとフォーカスが確立し、以降は前面切り替え
  を挟んでも維持される（sticky）。フォーカス確立後は scan code・仮想キーコードのどちらの
  矢印キー送出でも機能する（詳細は `window_controller_win.send_key` の docstring 参照）。
  縦書き右綴じでの物理キー対応 **Left=次ページ、Right=前ページ** を実機で確認し、
  `key_codes_for` の VERTICAL 反転ロジックと一致することを確認した。
- 運用上の注意: Windows では `--turn click` が最も確実。`--turn key` を使う場合は、
  実行前に一度コンテンツ内をクリックしてフォーカスを確立しておく（詳細は
  `docs/operations/setup-and-usage.md` 「Windows (Kindle for PC)」節）。

### エンドツーエンド

`calibrate` → `run --mode vertical --turn key --max-pages 3` で 3 ページの検索可能 PDF
（画像 + 日本語テキスト層）を生成できることを確認した。本文ページの抽出文字数は
1358 文字・1255 文字で読み順も正しく、ページごとに異なる画像（ページ送りが機能している
証跡）だった。`--turn click` バリアントでも同様に有効な PDF を生成できた。OCR エンジン側の
検証詳細（winocr/yomitoku）は ADR-011 参照。

## 追加決定: Windows での自動スキャン領域導出（2026-07-12）

### 背景

Windows には座標を手軽に計測する標準ツールがなく（macOS の `Cmd+Shift+4` ドラッグ表示に
相当する機能がない）、`calibrate` の手動 `--rect` 入力がユーザビリティ上の障壁になっていた。
本 ADR の決定により Kindle ウィンドウの DWM 拡張フレームを高精度に取得できるため、これを
使って `run` がスキャン領域を自動導出できないか検討した。

### 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| 手動 `calibrate` のみ（現状維持） | 実装変更不要。座標が明示的でユーザーが完全に制御できる | Windows には座標計測の標準ツールがなく、`--rect` 入力の心理的障壁が高い |
| DWM フレームからの自動導出（採用） | `calibrate` を省略でき、初回セットアップの障壁を大きく下げる。ウィンドウ位置変更にも都度追従する | 固定オフセット（DIP）に依存するため、アプリの UI レイアウト変更に弱い。リーダー内蔵ツールバー等、フレーム外の要素は除外できない |

### 決定

Windows では **`calibrate` を省略可能**にし、`run` が Kindle ウィンドウの DWM 拡張フレームから
スキャン領域を自動導出する（`window_controller_win.derive_scan_region` /
`platform_factory.auto_scan_region`）。`calibrate` は引き続き両 OS で利用可能で、Windows
でもカスタム領域で上書きしたい場合のオーバーライドとして機能する（保存済みキャリブレーション
があれば自動導出より優先）。macOS は座標計測が容易なため（`Cmd+Shift+4` ドラッグ表示）、
`calibrate` は引き続き必須のまま変更しない。

### 理由

- **WinUI カスタムタイトルバー**: Store 版アプリはクライアント領域**内側**に自前のタイトル
  バーを描画する（クラシックな Win32 キャプションバーと異なる）ため、`GetClientRect` の
  上端が DWM 拡張フレームの上端と一致してしまい、タイトルバーの除外に使えない。実測で
  背景色の切り替わりからタイトルバー高さ = **48 DIP** と判明。下部の「ページ N/M」フッター
  も同様に **48 DIP** で除外できることを実測。両者とも `GetDpiForWindow` で実 DPI（100%
  スケーリングなら 48px、150% なら 72px 相当）にスケールする。
- **仮想スクリーン境界へのクランプ**: DWM 拡張フレームの左端が仮想スクリーンから最大 1px
  はみ出す場合があるため、自動導出した領域は `virtual_screen_bounds()` との交差にクランプ
  する（`clamp_region_to_bounds`）。手動 `calibrate` の検証（`validate_region_in_bounds`）
  は従来どおり厳格なまま維持し、古いキャリブレーションの検出能力を損なわない。
- **最大面積ウィンドウの選択**: Kindle プロセスは複数のトップレベルウィンドウを同時に
  所有することがある（実際のリーダーウィンドウ、タイトルなしの 0x0 の幽霊ウィンドウ、
  ホバー時に現れる "Tooltip" ポップアップなど）。列挙順序はリーダーウィンドウが先頭とは
  限らないため、`_resolve_hwnd` は最大面積のウィンドウを選ぶよう変更した。

### 結果（影響）

- `run` は保存済みキャリブレーションがあればそれを優先し、なければ Windows でのみ自動導出、
  macOS では従来どおり `calibrate` 未設定エラーとする。
- calibrate なしの `run` がエンドツーエンドで動作することを実機確認した:
  自動導出領域 → 検索可能 PDF 生成において、タイトルバー・ページ番号フッターとも
  テキスト層に含まれない（フッター「ページ N/226」・ツールバー「Aa」が本文抽出テキストに
  出現しないことを確認）、本文ページの抽出文字数 1701 文字・1504 文字で正しい。
- リーダー内蔵ツールバー（フォント設定「Aa」・検索・ナビ矢印・下部スクラバー）はタイトル
  バーの下・本文領域の内側に表示されるトグル式オーバーレイのため、固定オフセットでは
  除外できない。表示されたままキャプチャするとページ画像に写り込む（運用上の注意は
  `docs/operations/setup-and-usage.md` 「Windows (Kindle for PC)」節参照）。

## 例外

- DWM 拡張フレーム境界は 100% スケーリング環境で画素単位一致を確認済み。150% 等の高 DPI
  スケーリング環境での座標一致検証は未実施。
- Windows 側の実機検証は Microsoft Store 版 "Amazon Kindle: Reading App" 1.0.18632 と
  Kindle for PC 2.7.1 で実施済み（上記「実機検証結果」節）。他バージョン・他 Windows
  ビルドでの動作は未検証。
- 自動スキャン領域導出のオフセット（上下 48 DIP）は 2026-07-12 時点の Kindle アプリ UI に
  基づく実測値の決め打ちであり、将来の UI レイアウト変更で不正確になる可能性がある。
  リーダー内蔵ツールバーの表示/非表示は固定オフセットでは検出・除外できない（上記
  「追加決定」節参照）。

## 参考資料

- ADR-011（Windows OCR エンジンの横書き/縦書き分割）
- ADR-007（macOS ネイティブキャプチャ、境界分離戦略の先例）
- ADR-008（フォーカス管理、前面化ロジックの先例）
- `docs/design/architecture.md` / `docs/design/modules.md`
