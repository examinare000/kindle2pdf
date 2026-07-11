# 詳細設計: モジュール

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-12
- 関連: `architecture.md` / `pipeline-and-states.md` / `../tech/data-contracts.md`

各モジュールを「責務 / インターフェース契約 / 依存 / エラー処理 / テスト観点」で示す。
シグネチャは契約の明確化のため記すが、実装本体は掲載しない（正本はコード）。
型名・座標系は `../tech/data-contracts.md` に従う。

## models
- **責務**: 共有する値型・列挙型の定義のみ（ロジックなし）。
- **契約**: `PageMode` / `TurnMethod` / `TurnDirection` / `ScreenRegion`(pt) / `Rect`(px) / `OcrWord` / `OcrResult`（`full_text` 導出） / `OptimizeConfig` / `RunConfig`（`stop_after`・`diff_threshold`・`click_point`・`focus_timeout_seconds` を含む）。
- **依存**: なし。
- **テスト観点**: ジオメトリ保持、`full_text` の連結、`RunConfig` 既定値（stop_after=2 / diff_threshold=0.02 / max_pages=999 / focus_timeout_seconds=60.0 等）。

## config_store
- **責務**: キャリブレーション（`ScreenRegion` + ディスプレイ ID）の JSON 永続化。
- **契約**: `save_calibration(region: ScreenRegion, display=0)` / `load_calibration() -> (ScreenRegion, int) | None`。保存先はコンストラクタ注入。
- **設計**: 書き込みは一時ファイル + `os.replace` でアトミックに行う。
- **エラー処理**: ファイル未存在は `None`（例外にしない）。破損 JSON は上位に伝播。
- **テスト観点**: 保存→読込のラウンドトリップ、未存在時 `None`、アトミック書き込み（途中の一時ファイルが正本を壊さない）。

## page_detector
- **責務**: 画像差分による「同一ページ判定」「安定判定」。純粋ロジック。
- **契約**: `difference_ratio(a, b) -> float(0..1)` / `is_same_page(a, b) -> bool` / `is_stable(frames) -> bool`。閾値はコンストラクタ注入。
- **設計**: 128×128 グレースケール縮小 → 16×16 グリッド化（Box フィルタで各 8×8 タイルの厳密平均）→ タイル平均差分の最大値 /255 を差分比率とする。余白の大きいページでの本文変化の希釈排除（ADR-009）。安定は直近 2 フレーム一致で真。終端の「連続一致」判定自体は Orchestrator が担う（本モジュールは単発判定に徹する）。公開定数 `_DOWNSCALE_SIZE=128` / `_TILE_GRID=16`。
- **テスト観点**: 同一→same、白黒→not same かつ比率≈1.0、直近 2 一致→stable。タイル最大差分が全画素平均以上になることを確認。

## image_optimizer
- **責務**: 表示層ラスタの最適化（縮小/モノクロ/JPEG）。**テキスト層座標には関与しない**（座標は PdfWriter が px→pt で処理）。
- **契約**: `to_bytes(img, cfg: OptimizeConfig) -> (bytes, format)`。`enabled=false` はロスレス(PNG)、`enabled=true` は必要に応じ縮小/モノクロ後に JPEG(quality) でエンコード。
- **設計**: `max_width` 超過時のみ縮小（拡大しない）。旧 `scale_bbox`／倍率返却は廃止（`data-contracts.md` §テキスト層参照）。
- **テスト観点**: 無効時ロスレス(PNG)で原寸、有効時に縮小・モノクロ・JPEG が反映、`max_width` 以下で非拡大、`jpeg_quality` 範囲外を弾く。

## ocr/base（OcrEngine 抽象 + FakeOcrEngine）
- **責務**: OCR を抽象化し差し替え可能にする。テスト用に台本を返す Fake を提供。
- **契約**: 抽象 `recognize(image, mode) -> OcrResult`。`FakeOcrEngine(result)` は与えた結果を返す。
- **テスト観点**: 抽象は直接インスタンス化不可、Fake の返却。

## ocr/reading_order（sort_reading_order）
- **責務**: OCR 結果を読み順（水平=上→下・左→右／垂直=右列→左列・列内上→下）へ整列する、OS に依存しない純粋関数。`ocr/apple_vision.py` から抽出し、winocr/yomitoku（`ocr/windows_ocr.py`）とも共有する。
- **契約**: `sort_reading_order(words: list[OcrWord], mode: PageMode) -> list[OcrWord]`。
- **設計**: 縦書きの列判定は「アンカー方式」（列の先頭語の x 座標を基準に許容差 `_COLUMN_TOLERANCE_PX=30px` 以内をグルーピング）。移動平均方式だと連鎖的な誤結合が起きるため不採用（詳細はコード内コメント参照）。
- **依存**: `models`（`OcrWord` / `PageMode`）のみ。
- **テスト観点**: 空リスト、水平ソート、垂直の列順序・列内順序、許容差境界（ちょうど 30px・31px 以上）でのグルーピング境界値。

## ocr/apple_vision（AppleVisionEngine）
- **責務**: `ocrmac` の適切なバックエンド選択（`mode` 依存）と適合。既定言語は日本語優先。**認識結果を読み順にソートしてから返す**。
- **注記**: `sort_reading_order`（およびその許容差定数 `_COLUMN_TOLERANCE_PX`）は `ocr/reading_order.py` へ移設済み。本モジュールは re-export のみを保持し、既存の `from kindle2pdf.ocr.apple_vision import sort_reading_order` は変わらず動作する（Windows 版 `ocr/windows_ocr.py` とも共有）。
- **契約**: `recognize(image, mode) -> OcrResult`。純粋関数 `_recognize_raw(image, languages, mode) -> list[...]` で backend dispatch。純粋関数 `normalized_to_rect(bbox, img_w, img_h) -> Rect`（正規化・左下原点 → px 左上原点）。純粋関数 `sort_reading_order(words, mode) -> list[OcrWord]`（`ocr/reading_order` から re-export）。
- **設計**:
  - `_recognize_raw` で `mode` に応じて backend を選択:
    - **VERTICAL** (`mode == PageMode.VERTICAL`): `ocrmac.OCR(image, framework="livetext", language_preference=languages, unit="line").recognize()`。LiveText は各縦列を 1 行として認識。**macOS Sonoma 以降必須**（ocrmac がそれ以前で ImportError）。
    - **HORIZONTAL** (default): `ocrmac.OCR(image, language_preference=languages).recognize()`。Vision framework。
  - Vision の返却順は保証がないため、結果をソート:
    - `horizontal`: 上→下・左→右（y → x）。
    - `vertical`: 列単位（x 降順、右から左へ）→列内上→下（各列内で y）。
  - 座標変換・ソートは純粋関数として単体テスト、実 OCR は手動 E2E。
- **エラー処理**: VERTICAL で ocrmac ImportError（pre-Sonoma）は例外伝播（silent fallback で空 PDF になることを避ける）。OCR 失敗語はスキップまたは低信頼度として扱い、ページ処理は継続。
- **テスト観点**: backend 選択の正確性（VERTICAL→LiveText / HORIZONTAL→Vision）、`normalized_to_rect` の Y 反転・スケール（既知入力→期待 Rect）、`sort_reading_order` が縦書きで右列→左列・列内上→下に整列（AI 連携時の全文品質を担保）。

## ocr/windows_ocr（WindowsOcrEngine、外部境界）
- **責務**: Windows での OCR。winocr（Windows.Media.Ocr、横書き）と yomitoku（縦書き、任意 extra）を `mode` に応じて振り分け、`ocr/apple_vision` の Vision/LiveText 分割（ADR-001/006）と対応する構造を提供する（ADR-011）。
- **契約**: `WindowsOcrEngine.recognize(image, mode) -> OcrResult`（`ocr/reading_order.sort_reading_order` を通してから返す）。純粋関数 `winocr_lines_to_words(raw) -> list[OcrWord]`（confidence 常に 1.0 — Windows.Media.Ocr が単語別信頼度を公開しないため）。純粋関数 `yomitoku_items_to_words(items) -> list[OcrWord]`（quad → 軸平行 Rect へ min/max 変換、confidence=`rec_score`、幅/高さは `normalized_to_rect` と同じく最小 1px にクランプ）。glue `_recognize_winocr_raw(image, language) -> list[(text, (x,y,w,h))]`（winocr 遅延 import。言語パック未導入時の `AssertionError` を、実際にリクエストした言語向けの `Add-WindowsCapability` ガイダンス付き `RuntimeError` へ変換）。glue `_recognize_yomitoku_raw(image) -> list[(content, quad, rec_score)]`（yomitoku 遅延 import、未導入は `uv sync --extra vertical-win` 案内の `RuntimeError`。PIL→BGR ndarray 変換後 `OCR(device="cpu")` へ渡す。解析器インスタンスはモジュールキャッシュ — モデルロードが高コストなため）。
- **設計**:
  - winocr==0.0.15 の `recognize_pil_sync(img, lang)` は "picklified" なネスト辞書
    （`{"lines": [{"words": [{"text", "bounding_rect": {"x","y","width","height"}}]}]}`）を返す
    （実機で確認済み）。座標はすでに px・左上原点で、Y 反転は不要（Vision の正規化・左下原点とは異なる）。
  - yomitoku（未インストール環境のため GitHub 上のソースを読んで確認、実行しての確認はしていない）:
    `OCR(device=...)` の**既定値は `"cuda"`** なので、CPU 専用の本デプロイでは `device="cpu"` を明示。
    `analyzer(bgr_ndarray) -> (OCRSchema, vis)`、`OCRSchema.words: list[WordPrediction]` で
    各 `WordPrediction` は `.points`（quad）/ `.content` / `.rec_score` を持つ。
- **依存**: `winocr`（win32 限定、必須）・`yomitoku`（win32 限定、`vertical-win` extra、任意）・`ocr/reading_order`・`ocr/base`。
- **エラー処理**: 言語パック未導入 → `RuntimeError`（正しい言語向けの `Add-WindowsCapability` 案内）。yomitoku 未インストール → `RuntimeError`（`uv sync --extra vertical-win` 案内）。
- **テスト観点**: 両純粋関数の値ベース変換（confidence 固定・quad→Rect・1px クランプ）、`_recognize_winocr_raw`/`_recognize_yomitoku_raw` のフェイクモジュール注入による API 形状確認（winocr の picklified 辞書形状・yomitoku の `device="cpu"` 明示・解析器キャッシュ・PIL→BGR 変換）、`WindowsOcrEngine.recognize` の mode 別振り分け（VERTICAL で winocr 未使用・HORIZONTAL で yomitoku 未使用）と読み順ソート適用。実認識精度・縦書き列順序の実機検証は未実施（実機検証対象）。

## pdf_writer
- **責務**: ページごとに画像を表示層、OCR テキストを不可視層に重ねて追記し、メタデータを付けて保存。**px→pt 変換とページ pt サイズの決定**を担う。mode 依存のテキスト配置（縦書き対応）も実装。
- **契約**: コンストラクタで新規/再開モードを受け取る（新規=空ドキュメント、再開=既存 PDF を再オープン）。`add_page(image_bytes, page_size_pt: (w,h), ocr_result: OcrResult, ocr_image_px_size: (w,h), mode: PageMode)` / `page_count() -> int` / `finalize(title, author)`。純粋関数 `insert_spec_for(word, scale_x, scale_y, mode) -> ((x_pt, y_pt), fontsize_pt, rotate)`。
- **設計**:
  - ページは `page_size_pt`（= キャリブレーション領域の pt）で作る。テキストは倍率 `s = page_pt/ocr_px` で配置。
  - **縦書き対応** (`mode == PageMode.VERTICAL`):
    - 縦長 bbox（height > width）かつ 2 文字以上（列判定）の OCR 語に対して、`insert_spec_for` が特別配置を計算:
      - `rotate=270`: テキストが上から下へ流れるように配置。
      - `fontsize = height_pt / len(word.text)`: グリフピッチが実列幅と一致（ページ外クリップ防止）。
      - `origin = (x_pt, y_pt)`: bbox の左上コーナー（rotate=270 下でグリフが +x 方向に伸びるため、水平配置と同じ規約）。
    - それ以外（横書きラベル、1 文字）は従来の horizontal 配置（rotate=0）。
  - フォント/幅/高さは最小 1pt にクランプ（px→pt 極度の縮小対策）。
  - **永続化タイミング**: `add_page` ごとに **PyMuPDF の incremental save** でディスクへ反映し、
    全体の再シリアライズ（O(n²) I/O）を避ける。新規文書は初回のみフル保存して file-backed 化し、
    以降は incremental で差分のみ追記（`save(path, incremental=True, encryption=PDF_ENCRYPT_KEEP)`）。
    incremental save は追記型のため、途中クラッシュ時も直前の有効な startxref までは読める。
  - 日本語は組込み CJK フォント。挿入語が抽出できない場合は TextWriter/Font 方式へ切替（抽出可能となる方式を採用）。実装着手前に「1 ページ・日本語 CJK・不可視」の最小 PoC で実 PDF ビューアでの検索可否を確認（ADR-003）。
- **エラー処理**: 保存先ディレクトリを生成。書き込み失敗は上位へ伝播。再開モードで既存 PDF が壊れている/開けない場合は明示エラー。
- **テスト観点**: 保存後に不可視テキストが `get_text` で抽出できる、メタ Title 設定、複数ページ追記、`page_count` が実ページ数を返す、極端な px→pt 縮小でフォント/bbox が 0 にならない、縦書き列が rotate=270・正しい fontsize で配置・抽出・検索可能（実 PDF ビューアでの確認含む）。

## checkpoint
- **責務**: 追記済みページ数・出力先・最終ページ画像ハッシュ・進行中ページ SHA を記録し再開位置を返す。
- **契約**: `pages_done() -> int` / `output_pdf() -> str|None` / `last_page_sha() -> str|None` / `in_flight_sha() -> str|None` / `record(page_number, output_pdf, last_page_sha)` / `mark_in_flight(sha)` / `clear()`。
- **設計**:
  - アトミック書き込み（一時ファイル + `os.replace`）。
  - `mark_in_flight(sha)` は SHA を記録し直後に persist（turn_page 前に呼ぶことで、turn 後クラッシュを検出可能に）。
  - `record(...)` は in_flight を消去する（コミット完了を記録）。
  - 旧形式 JSON（in_flight_sha キー未存在）は後方互換で None として読む（`.get("in_flight_sha")`）。
- **テスト観点**: 新規 0、record 後に別インスタンスで再開値、mark_in_flight/in_flight_sha、clear で全消去、アトミック書き込み、旧形式 JSON ロード時 in_flight=None。

## screen_capturer（外部境界）
- **責務**: 保存済み `ScreenRegion`（pt・グローバル＝サブディスプレイ対応）を Quartz ネイティブでキャプチャし PIL 画像（px）を返す。一時ファイル不要。
- **契約**: `capture(region: ScreenRegion) -> Image`。初回呼び出し時に権限キャッシュ確認。
- **設計**:
  - **純粋関数 2 つ** 契約と副作用なし：
    - `resolve_display(region, displays) -> (display_id, local_rect)`：グローバル座標 region を対象ディスプレイとローカル矩形に変換。region が displays に含まれなければ ValueError（キャリブレーション再実行案内）。
    - `bgra_bytes_to_rgb_image(raw, width, height, bytes_per_row) -> Image`：BGRA（32bpp little-endian）ピクセル列を PIL RGB に変換。行パディング対応。
  - **glue 関数 3 つ** テスト時の monkeypatch 対象：
    - `list_displays() -> [(display_id, (x, y, w, h))]`：`CGGetActiveDisplayList` + `CGDisplayBounds` のラッパー。
    - `capture_display_rect(display_id, local_rect) -> (raw_bytes, width, height, bytes_per_row)`：`CGDisplayCreateImageForRect` のラッパー。CGImage=None または bitmap 形式が想定外（32bpp little-endian alpha-first ではない）なら RuntimeError。
    - `check_screen_capture_access() -> bool`：`CGPreflightScreenCaptureAccess` で権限状態を返す。
  - **ScreenCapturer クラス** `capture` メソッド：
    - 初回呼び出し時に権限をキャッシュ確認。未許可なら Screen Recording 権限案内付き RuntimeError で停止。
    - **戻り値画像の実寸(px)は入力 region(pt) と一致しない場合がある**（Retina では px = pt × backing_scale）。この px 実寸が後続の OCR・px→pt 変換の基準となる。
- **エラー処理**: resolve_display が region を含むディスプレイを見つけられない → ValueError。capture_display_rect で CGImage=None または bitmap 形式エラー → RuntimeError。権限未許可 → RuntimeError（prefile で明示化）。
- **テスト観点**: resolve_display の座標変換と境界外検出、bgra_bytes_to_rgb_image の BGRA→RGB 変換と行パディング、list_displays の Fake、capture_display_rect の bitmap 形式検証と CGImage=None エラー。実キャプチャ（権限・Retina での px≠pt・マルチディスプレイ）は手動 E2E。

## screen_capturer_win（WindowsScreenCapturer、外部境界）
- **責務**: Windows での画面キャプチャ（mss ベース）。`screen_capturer.py`（macOS 版）と役割は同じだが、両 OS の入力形状が異なるため共有抽象化はせず、意図的に近い構造の独立実装とする（ADR-010）: Windows は仮想スクリーン 1 つの矩形境界を扱えばよく、mss の `ScreenShot.bgra` は常にタイトパック（行パディングなし、実測確認済み: 幅 7px でも `len(bgra) == 7*3*4`）である一方、macOS は複数 `CGDisplay` 座標系・行パディングがありうる。
- **契約**: `WindowsScreenCapturer.capture(region: ScreenRegion) -> Image`。純粋関数 `bgra_bytes_to_rgb_image(raw, width, height) -> Image`（stride 引数なし、常に `width*4`）。純粋関数 `validate_region_in_bounds(region, virtual_bounds) -> None`（範囲外は `ValueError`、再キャリブレーション案内）。glue `virtual_screen_bounds() -> (x,y,w,h)`（`GetSystemMetrics` の `SM_XVIRTUALSCREEN` 等 4 種）。glue `grab_region(region) -> (raw_bgra, width, height)`（mss 遅延 import、モジュールキャッシュされた `mss.MSS()` インスタンスを再利用 — インスタンス生成コストが高いため）。
- **エラー処理**: 領域が仮想スクリーン境界外 → `ValueError`。mss の `ScreenShotError`・要求サイズ不一致 → `RuntimeError`。
- **テスト観点**: BGRA→RGB 変換、境界判定（負座標の仮想スクリーン原点を含む）、`virtual_screen_bounds` の `GetSystemMetrics` 呼び出し（monkeypatch）、`grab_region` のフェイク mss モジュール注入によるインスタンスキャッシュ・エラー変換確認。実キャプチャ・DPI スケーリング環境での座標一致は手動 E2E。
- **macOS との違い**: 権限プリフライト不要（TCC 相当の画面収録許可が Windows には存在しないため）。

## window_utils（clean_window_title / derive_park_point）
- **責務**: mac/win 両方の WindowController 実装が共有する、OS に依存しない純粋関数。`window_controller.py` から抽出。
- **契約**: `clean_window_title(raw: str | None, suffixes: Sequence[str] = (" - Kindle",)) -> str`（先頭一致する最初の suffix を除去。既定値では mac の旧来動作と完全互換）。`derive_park_point(region: ScreenRegion, window_frame: tuple | None) -> tuple[float, float]`。
- **依存**: `models`（`ScreenRegion`）のみ。
- **テスト観点**: 複数 suffix 候補での先頭一致優先、非一致時の素通し、`None`/空文字の安全な扱い、`derive_park_point` の window_frame 有無での分岐・負の座標の非クランプ。

## window_controller（外部境界）
- **責務**: Kindle の前面化、ウィンドウタイトル取得、ページ送り（キー送出/クリック、綴じ方向対応）、フォーカス判定・復帰、カーソル退避。
- **注記**: `clean_window_title` と `derive_park_point` は `window_utils.py` へ移設済み。本モジュールは re-export のみを保持し、既存の import は変わらず動作する（Windows 版 `window_controller_win.py` とも共有）。
- **契約**: `activate()` / `get_window_title() -> str | None` / `turn_page(method, direction, mode, click_point)` / `is_frontmost() -> bool` / `ensure_frontmost() -> bool` / `get_window_frame() -> (x,y,w,h)|None` / `park_cursor(region)` / 純粋関数 `key_code_for(direction, mode) -> int` / 純粋関数 `clean_window_title(raw) -> str`（`window_utils` から re-export） / 純粋関数 `parse_window_frame(pos_raw, size_raw) -> frame|None` / 純粋関数 `derive_park_point(region, frame) -> (x,y)`（`window_utils` から re-export） / glue 関数 `frontmost_app_name() -> str|None` / glue 関数 `post_mouse_move(x, y) -> None`。
- **設計**:
  - `is_frontmost()`: `frontmost_app_name() == self.process_name`（AppKit NSWorkspace、約 0.01ms）で前面判定。System Events osascript（約 500-600ms）は不採用。
  - `ensure_frontmost() -> bool`: 判定→activate→0.5s 待機→再判定を最大 3 試行。成功時 True、失敗時 False 返却。
  - `get_window_frame()`: System Events で front window の position/size を取得、pure 関数 `parse_window_frame` で解析。失敗時 None（見出し window frame 取得不可時は parse して回避）。
  - `park_cursor(region)`: `get_window_frame()` で Kindle ウィンドウ矩形を取得（失敗時 region fallback）→ pure 関数 `derive_park_point` で右上外側 `(x+w+60, y-60)` を導出 → glue `post_mouse_move` で Quartz CGEventPost の mouse-moved イベント合成で実際に cursor を移動。AppleScript cursor 制御は pointer を動かさないため使わない。
  - `key_code_for(direction, mode)` は mode 依存のキーコード対応:
    - **HORIZONTAL** (left-bound): `NEXT=124`(→)、`PREV=123`(←)。従来通り。
    - **VERTICAL** (right-bound): `NEXT=123`(←)、`PREV=124`(→)。右から左へ読む綴じ方向に対応。
  - `turn_page(method, direction, mode, click_point)` は method を分岐し、key 送出時に mode 別キーコードを使用、click 時に click_point を適用。
  - `click_point` は pt・グローバル座標。タイトル取得失敗時は `None`（呼び出し側が既定名にフォールバック）。
  - `frontmost_app_name()` / `post_mouse_move()` は glue：テスト時に monkeypatch で Fake に置き換え可。
  - `parse_window_frame()` / `derive_park_point()` は pure：値ベースで単体テスト可。
- **エラー処理**: CLICK で `click_point` 未指定は `ValueError`。外部ツール失敗は例外。
- **テスト観点**: mode 別キーコード対応（HORIZONTAL/VERTICAL 両方）、method 分岐（osascript/cliclick）と引数、click_point 欠如エラー、`clean_window_title` の整形、`is_frontmost()` の前面判定、`parse_window_frame` の座標解析、`derive_park_point` の右上外側導出、glue 関数の monkeypatch テスト。実操作・実タイトル取得は手動 E2E。

## window_controller_win（WindowsWindowController、外部境界）
- **責務**: Windows での Kindle ウィンドウ制御（ctypes ベース）。`window_controller.py`（macOS 版）と同じ公開面（`activate`/`is_frontmost`/`ensure_frontmost`/`get_window_frame`/`get_window_title`/`park_cursor`/`turn_page`）を提供し、Orchestrator からは両 OS 実装を区別なく扱える（ADR-010）。
- **契約**: 純粋関数 `key_codes_for(direction, mode) -> (vk, scan)`（mac の `_KEY_CODES` と同じ綴じ方向ロジックを踏襲するが実機未検証）。純粋関数 `matches_kindle_process(image_path, exe_names) -> bool`（basename・大小無視比較）。glue: `enumerate_top_level_windows()` / `get_process_image_path(pid)` / `get_foreground_window_pid()` / `get_window_text(hwnd)` / `get_extended_frame(hwnd)`（`DWMWA_EXTENDED_FRAME_BOUNDS`、失敗時 `GetWindowRect` フォールバック） / `is_window_valid(hwnd)` / `bring_to_foreground(hwnd)`（`ShowWindow` + ALT タップ + `SetForegroundWindow`） / `send_key(vk, scan)` / `send_click(x, y)` / `set_cursor_pos(x, y)`。`WindowsWindowController` クラス。
- **設計**:
  - `ctypes` の import はモジュールトップ（どの OS でも可能）だが、`ctypes.windll` 参照はすべて関数内に隔離 — `window_controller_win.py` 自体は macOS でも import 可能（純粋関数のテストが全 OS で走る）。
  - `SendInput` 用の構造体（`RECT`/`KEYBDINPUT`/`MOUSEINPUT`/`INPUT`）はプレーンな `ctypes` 型のみで定義し、`ctypes.wintypes` は使わない（クロスプラットフォーム import 安全性を優先）。
  - 前面化は Windows の「foreground lock」制限を回避するため、ALT キーの down/up タップを `SendInput` で合成してから `SetForegroundWindow` を呼ぶ（プロセスが直近の入力を生成した扱いになる、広く知られた回避策）。
- **エラー処理**: `activate()` で Kindle ウィンドウが見つからない → `RuntimeError`。`turn_page(CLICK, ...)` で `click_point` 未指定 → `ValueError`。
- **テスト観点**: キーコード対応表（mac 版とのペアリティ確認含む）、プロセス名一致判定、全 glue 関数を monkeypatch した状態での `activate`/`is_frontmost`/`ensure_frontmost`/`get_window_frame`/`get_window_title`/`park_cursor`/`turn_page` の分岐確認（実際のフォーカス奪取・マウス移動・キー送出は一切発生させない）。実機でのウィンドウタイトル書式・プロセス exe 名・矢印キーでの実送り・フォーカス復帰は実機検証対象。

## calibrator
- **責務**: `ScreenRegion` の妥当性検証後に ConfigStore へ保存。
- **契約**: `calibrate(region: ScreenRegion, display=0)` / 例外 `InvalidRegionError`。
- **テスト観点**: 正常保存、幅/高さ 0 以下で `InvalidRegionError`。

## orchestrator
- **責務**: 依存注入された各モジュールでパイプライン（`pipeline-and-states.md`）を回す。終端・重複・中断復帰・安全弁を適用。先行ページ送り（turn_page を OCR/PDF 追記より先に発行）を実装。**毎フレーム前面判定＋フォーカス復帰ルーチン**（NFR-01）を実装。
- **契約**: コンストラクタで `capturer / detector / ocr / optimizer / pdf / window / checkpoint / region` を受け取り、`run(config: RunConfig)` を実行。`stop_after`・`diff_threshold`・`focus_timeout_seconds` は `RunConfig` から取得。
- **起動時チェック**: 
  - in_flight_sha が非 None なら UserWarning（turn 後クラッシュの可能性・1 ページ欠落の恐れ・Kindle を 1 ページ戻して再実行すべし）を発行して続行。
  - `park_cursor(region)` を 1 回実行（オーバーレイ初期化）。
- **再開時の整合性検証**: 起動時に `checkpoint.pages_done()` と `pdf.page_count()`（既存 PDF）を突き合わせ、不一致なら警告し安全側に調停（小さい方を採用）。再開直後のキャプチャが `last_page_sha` と一致した場合は「送り未完」とみなし**再追記せずページ送りして続行**する（最終ページの二重追記防止。警告は出さない）。表示位置の大ズレは自動判定しない（運用手順で担保。`pipeline-and-states.md` §5）。
- **毎フレームフォーカスゲート** （ADR-008）:
  - 各キャプチャ確定直後に `window.is_frontmost()` 判定
  - False なら「フレーム破棄→`_recover_focus(config)` 呼び出し→continue（ループ再開）」で、当該フレームが比較・SHA・turn に到達しない（streak 汚染・キー漏れを構造的に防止）
  - True ならそのまま続行（比較分岐へ）
- **`_recover_focus(config)` 復帰ルーチン**:
  1. `ensure_frontmost()` 試行（最大 3 回）。成功なら `park_cursor()` 実行して return（警告なし、自動回復）
  2. 失敗なら、警告「Kindle が最前面でない。自動再開を待つ」を 1 回発行（同一フォーカス喪失エピソード内で重複発行しない）
  3. 受動ポーリング（`is_frontmost()` のみ、activate 呼ばない）2 秒間隔、最大 `ceil(focus_timeout_seconds / 2)` 回
  4. 復帰検出時 → `activate()` + `park_cursor()` して return
  5. タイムアウト超過 → `RuntimeError("Kindle did not return to front within {focus_timeout_seconds:.0f}s")` で停止（checkpoint 保持、再実行で追記再開）
- **同一ページ判定時の one-shot recovery** （残余ケース対策）:
  - `same_streak == 1` のときのみ（連続一致の初回）、「キー送出は効いたが表示反映待ち」の残余ケース用に
    `activate()` + `park_cursor()` を 1 回実行（その後 turn_page）
  - `same_streak >= 2` では recovery なし（stop_after の判定に委ねる）
- **コミット分岐の順序** 新規ページ時：
  1. SHA 計算
  2. `checkpoint.mark_in_flight(sha)` — 進行中マーク（turn 後クラッシュ検出用）
  3. `window.turn_page()` — **OCR/PDF より先に発行**、ページめくりアニメを並列実行
  4. `ocr.recognize()`・`optimizer.to_bytes()`・`pdf.add_page()` — ページめくり中に実行
  5. `checkpoint.record()` — in_flight マーク消去（コミット完了）
  この順序により、メモリバウンドな OCR/encode 処理がページめくり時間と重複し、全体スループット向上。
- **安全弁の累積判定**: ループ条件は `pages_done_at_start + local_pages < max_pages`（再開を跨いでも上限が有効）。
- **0 ページ防止**: 1 ページも追記せず終端した場合は空 PDF を生成せずエラー終了する。
- **完了時のクリア**: `finalize` 成功後に `checkpoint.clear()` を呼び、同一出力先・同一書名の次回実行が前回の再開状態を引き継がないようにする。
- **依存が満たすメソッド契約**: `capturer.capture(region)` / `detector.is_same_page(a,b)`・`is_stable(frames)` / `ocr.recognize(img,mode)` / `optimizer.to_bytes(img,cfg)` / `pdf.add_page(bytes,page_pt,result,ocr_px)`・`page_count()`・`finalize(title,author)` / `window.turn_page(method,direction,mode,click_point)` / `window.is_frontmost()`・`ensure_frontmost()`・`park_cursor(region)` / `checkpoint.record(n,path,sha)`・`mark_in_flight(sha)`・`pages_done()`・`last_page_sha()`・`in_flight_sha()`。
- **テスト観点**: N ユニークページ後に stop_after 連続一致で終端し finalize、終端が来なくても max_pages で停止、重複ページ非追記、0 ページでエラー、再開時に page_count と pages_done 不一致を検出、累積 max_pages が再開を跨いで有効、mark_in_flight/in_flight_sha/record による turn 後クラッシュ検出とリカバリ（prev_sha スキップ分岐）、毎フレーム is_frontmost で False フレーム破棄、_recover_focus の自動復帰＋受動ポーリング＋タイムアウト、same_streak==1 の one-shot recovery。

## platform_factory
- **責務**: 実行時の `sys.platform` 判定により、画面キャプチャ・ウィンドウ制御・OCR エンジンの具象実装を選択する（ADR-010）。CLI 起動時の DPI awareness 初期化（Windows のみ）も担う。
- **契約**: `default_ocr_engine_name() -> str`（darwin→"apple" / win32→"windows"、他は `RuntimeError`）。`create_capturer()`（darwin→`ScreenCapturer` / win32→`WindowsScreenCapturer`）。`create_window_controller()`（darwin→`WindowController` / win32→`WindowsWindowController`）。`create_ocr_engine(name, mode) -> OcrEngine`（"apple" は darwin のみ・"windows" は win32 のみ。win32 + VERTICAL は yomitoku の `importlib.util.find_spec` プリフライトを行い、未導入なら `ValueError`）。`bootstrap_platform() -> None`（win32 で Per-Monitor-V2 DPI awareness 設定、darwin は no-op）。
- **設計**: プラットフォーム固有 import（Quartz/AppKit の mac クラス、`ctypes.windll` の win32 グルー）はすべて関数内で遅延実行し、モジュール自体はどの OS でも import 可能に保つ。DPI awareness 設定は「純粋な分岐判断」（`bootstrap_platform` / `_set_per_monitor_v2_dpi_awareness` の try→fallback→swallow ロジック）と「ctypes グルー」（`_set_process_dpi_awareness_context` / `_set_process_dpi_awareness`）を分離。
- **エラー処理**: 未対応プラットフォームは `RuntimeError`。OCR 名とプラットフォームの不一致・不明な OCR 名・yomitoku 未導入は `ValueError`（それぞれ対処法を案内するメッセージ）。
- **テスト観点**: `sys.platform` を monkeypatch した分岐ロジック（全 OS で実行可能）。darwin 側の実クラス取得は `sys.modules` へのフェイクモジュール注入（AppKit/Quartz の実 import を要求する構成要素の代わり）で確認。win32 側の実クラス取得は実際に import/構築（コンストラクタが Win32 API に触れないため）。DPI awareness の try/fallback/swallow ロジックは glue 関数を monkeypatch して確認。

## cli
- **責務**: `calibrate`（領域保存）・`run`（設定組み立て → 具象を結線して Orchestrator 起動）。出力 PDF（`<output_dir>/<title>.pdf`）とチェックポイント（`<output_dir>/.<title>.checkpoint.json`、書名スコープ）のパス決定も担う。
- **契約（オプション）**: `../tech/data-contracts.md` §5 および PRD 準拠。数値は範囲検証、`title` はサニタイズ、`--turn click` は `--click-point` 必須。`title` 未指定時は `window.get_window_title()`→整形→フォールバック（`book`）。`run` はキャリブレーション未設定で明示エラー・非ゼロ終了。
- **テスト観点**: calibrate 保存、run 未設定エラー、run が Orchestrator を 1 回起動（モック）、範囲外数値を弾く、危険な title がサニタイズされる、`--turn click` で click_point 欠如をエラーにする。
