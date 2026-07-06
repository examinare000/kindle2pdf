# 詳細設計: モジュール

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-06
- 関連: `architecture.md` / `pipeline-and-states.md` / `../tech/data-contracts.md`

各モジュールを「責務 / インターフェース契約 / 依存 / エラー処理 / テスト観点」で示す。
シグネチャは契約の明確化のため記すが、実装本体は掲載しない（正本はコード）。
型名・座標系は `../tech/data-contracts.md` に従う。

## models
- **責務**: 共有する値型・列挙型の定義のみ（ロジックなし）。
- **契約**: `PageMode` / `TurnMethod` / `TurnDirection` / `ScreenRegion`(pt) / `Rect`(px) / `OcrWord` / `OcrResult`（`full_text` 導出） / `OptimizeConfig` / `RunConfig`（`stop_after`・`diff_threshold`・`click_point` を含む）。
- **依存**: なし。
- **テスト観点**: ジオメトリ保持、`full_text` の連結、`RunConfig` 既定値（stop_after=2 / diff_threshold=0.02 / max_pages=999 等）。

## config_store
- **責務**: キャリブレーション（`ScreenRegion` + ディスプレイ ID）の JSON 永続化。
- **契約**: `save_calibration(region: ScreenRegion, display=0)` / `load_calibration() -> (ScreenRegion, int) | None`。保存先はコンストラクタ注入。
- **設計**: 書き込みは一時ファイル + `os.replace` でアトミックに行う。
- **エラー処理**: ファイル未存在は `None`（例外にしない）。破損 JSON は上位に伝播。
- **テスト観点**: 保存→読込のラウンドトリップ、未存在時 `None`、アトミック書き込み（途中の一時ファイルが正本を壊さない）。

## page_detector
- **責務**: 画像差分による「同一ページ判定」「安定判定」。純粋ロジック。
- **契約**: `difference_ratio(a, b) -> float(0..1)` / `is_same_page(a, b) -> bool` / `is_stable(frames) -> bool`。閾値はコンストラクタ注入。
- **設計**: 64×64 グレースケール縮小の平均絶対差 /255 を差分比率とする。安定は直近 2 フレーム一致で真。終端の「連続一致」判定自体は Orchestrator が担う（本モジュールは単発判定に徹する）。
- **テスト観点**: 同一→same、白黒→not same かつ比率≈1.0、直近 2 一致→stable。

## image_optimizer
- **責務**: 表示層ラスタの最適化（縮小/モノクロ/JPEG）。**テキスト層座標には関与しない**（座標は PdfWriter が px→pt で処理）。
- **契約**: `to_bytes(img, cfg: OptimizeConfig) -> (bytes, format)`。`enabled=false` はロスレス(PNG)、`enabled=true` は必要に応じ縮小/モノクロ後に JPEG(quality) でエンコード。
- **設計**: `max_width` 超過時のみ縮小（拡大しない）。旧 `scale_bbox`／倍率返却は廃止（`data-contracts.md` §テキスト層参照）。
- **テスト観点**: 無効時ロスレス(PNG)で原寸、有効時に縮小・モノクロ・JPEG が反映、`max_width` 以下で非拡大、`jpeg_quality` 範囲外を弾く。

## ocr/base（OcrEngine 抽象 + FakeOcrEngine）
- **責務**: OCR を抽象化し差し替え可能にする。テスト用に台本を返す Fake を提供。
- **契約**: 抽象 `recognize(image, mode) -> OcrResult`。`FakeOcrEngine(result)` は与えた結果を返す。
- **テスト観点**: 抽象は直接インスタンス化不可、Fake の返却。

## ocr/apple_vision（AppleVisionEngine）
- **責務**: `ocrmac` の適切なバックエンド選択（`mode` 依存）と適合。既定言語は日本語優先。**認識結果を読み順にソートしてから返す**。
- **契約**: `recognize(image, mode) -> OcrResult`。純粋関数 `_recognize_raw(image, languages, mode) -> list[...]` で backend dispatch。純粋関数 `normalized_to_rect(bbox, img_w, img_h) -> Rect`（正規化・左下原点 → px 左上原点）。純粋関数 `sort_reading_order(words, mode) -> list[OcrWord]`。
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
- **責務**: 追記済みページ数・出力先・最終ページ画像ハッシュを記録し再開位置を返す。
- **契約**: `pages_done() -> int` / `output_pdf() -> str|None` / `last_page_sha() -> str|None` / `record(page_number, output_pdf, last_page_sha)` / `clear()`。
- **設計**: アトミック書き込み（一時ファイル + `os.replace`）。
- **テスト観点**: 新規 0、record 後に別インスタンスで再開値、clear で消去、アトミック書き込み。

## screen_capturer（外部境界）
- **責務**: 保存済み `ScreenRegion`（pt・グローバル＝サブディスプレイ対応）をキャプチャし PIL 画像（px）を返す。
- **契約**: `capture(region: ScreenRegion) -> Image`。純粋関数 `build_screencapture_command(region, path) -> list[str]`。
- **設計**: コマンド組み立てを純粋関数に分離しテスト。実行と一時ファイル管理は薄く。**戻り値画像の実寸(px)は入力 region(pt) と一致しない場合がある**（Retina では px = pt × backing_scale）。この px 実寸が後続の OCR・px→pt 変換の基準となる。
- **エラー処理**: `screencapture` 非ゼロ終了は例外。権限未許可は上位で判別し警告。
- **テスト観点**: コマンドに領域(pt)・出力パスを含む、subprocess モックで画像返却。実キャプチャ（Retina での px≠pt 確認含む）は手動 E2E。

## window_controller（外部境界）
- **責務**: Kindle の前面化、ウィンドウタイトル取得、ページ送り（キー送出/クリック、綴じ方向対応）。
- **契約**: `activate()` / `get_window_title() -> str | None` / `turn_page(method, direction, mode, click_point)` / 純粋関数 `key_code_for(direction, mode) -> int` / 純粋関数 `clean_window_title(raw) -> str`（末尾の " - Kindle" 等を除去）。
- **設計**:
  - `key_code_for(direction, mode)` は mode 依存のキーコード対応:
    - **HORIZONTAL** (left-bound): `NEXT=124`(→)、`PREV=123`(←)。従来通り。
    - **VERTICAL** (right-bound): `NEXT=123`(←)、`PREV=124`(→)。右から左へ読む綴じ方向に対応。
  - `turn_page(method, direction, mode, click_point)` は method を分岐し、key 送出時に mode 別キーコードを使用、click 時に click_point を適用。
  - `click_point` は pt・グローバル座標。タイトル取得失敗時は `None`（呼び出し側が既定名にフォールバック）。
- **エラー処理**: CLICK で `click_point` 未指定は `ValueError`。外部ツール失敗は例外。
- **テスト観点**: mode 別キーコード対応（HORIZONTAL/VERTICAL 両方）、method 分岐（osascript/cliclick）と引数、click_point 欠如エラー、`clean_window_title` の整形。実操作・実タイトル取得は手動 E2E。

## calibrator
- **責務**: `ScreenRegion` の妥当性検証後に ConfigStore へ保存。
- **契約**: `calibrate(region: ScreenRegion, display=0)` / 例外 `InvalidRegionError`。
- **テスト観点**: 正常保存、幅/高さ 0 以下で `InvalidRegionError`。

## orchestrator
- **責務**: 依存注入された各モジュールでパイプライン（`pipeline-and-states.md`）を回す。終端・重複・中断復帰・安全弁を適用。
- **契約**: コンストラクタで `capturer / detector / ocr / optimizer / pdf / window / checkpoint / region` を受け取り、`run(config: RunConfig)` を実行。`stop_after`・`diff_threshold` は `RunConfig` から取得。
- **再開時の整合性検証**: 起動時に `checkpoint.pages_done()` と `pdf.page_count()`（既存 PDF）を突き合わせ、不一致なら警告し安全側に調停（小さい方を採用）。再開直後のキャプチャが `last_page_sha` と一致した場合は「送り未完」とみなし**再追記せずページ送りして続行**する（最終ページの二重追記防止。警告は出さない）。表示位置の大ズレは自動判定しない（運用手順で担保。`pipeline-and-states.md` §5）。
- **安全弁の累積判定**: ループ条件は `pages_done_at_start + local_pages < max_pages`（再開を跨いでも上限が有効）。
- **0 ページ防止**: 1 ページも追記せず終端した場合は空 PDF を生成せずエラー終了する。
- **完了時のクリア**: `finalize` 成功後に `checkpoint.clear()` を呼び、同一出力先・同一書名の次回実行が前回の再開状態を引き継がないようにする。
- **依存が満たすメソッド契約**: `capturer.capture(region)` / `detector.is_same_page(a,b)`・`is_stable(frames)` / `ocr.recognize(img,mode)` / `optimizer.to_bytes(img,cfg)` / `pdf.add_page(bytes,page_pt,result,ocr_px)`・`page_count()`・`finalize(title,author)` / `window.turn_page(method,direction,point)` / `checkpoint.record(n,path,sha)`・`pages_done()`・`last_page_sha()`。
- **テスト観点**: N ユニークページ後に stop_after 連続一致で終端し finalize、終端が来なくても max_pages で停止、重複ページ非追記、0 ページでエラー、再開時に page_count と pages_done 不一致を検出、累積 max_pages が再開を跨いで有効。

## cli
- **責務**: `calibrate`（領域保存）・`run`（設定組み立て → 具象を結線して Orchestrator 起動）。出力 PDF（`<output_dir>/<title>.pdf`）とチェックポイント（`<output_dir>/.<title>.checkpoint.json`、書名スコープ）のパス決定も担う。
- **契約（オプション）**: `../tech/data-contracts.md` §5 および PRD 準拠。数値は範囲検証、`title` はサニタイズ、`--turn click` は `--click-point` 必須。`title` 未指定時は `window.get_window_title()`→整形→フォールバック（`book`）。`run` はキャリブレーション未設定で明示エラー・非ゼロ終了。
- **テスト観点**: calibrate 保存、run 未設定エラー、run が Orchestrator を 1 回起動（モック）、範囲外数値を弾く、危険な title がサニタイズされる、`--turn click` で click_point 欠如をエラーにする。
