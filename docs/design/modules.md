# 詳細設計: モジュール

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-02
- 関連: `architecture.md` / `pipeline-and-states.md` / `../tech/data-contracts.md`

各モジュールを「責務 / インターフェース契約 / 依存 / エラー処理 / テスト観点」で示す。
シグネチャは契約の明確化のため記すが、実装本体は掲載しない（正本はコード）。
型名・座標系は `../tech/data-contracts.md` に従う。

## models
- **責務**: 共有する値型・列挙型の定義のみ（ロジックなし）。
- **契約**: `PageMode` / `TurnMethod` / `TurnDirection` / `Rect` / `OcrWord` / `OcrResult`（`full_text` 導出） / `OptimizeConfig` / `RunConfig`。
- **依存**: なし。
- **テスト観点**: ジオメトリ保持、`full_text` の連結、`RunConfig` 既定値。

## config_store
- **責務**: キャリブレーション（矩形 + ディスプレイ ID）の JSON 永続化。
- **契約**: `save_calibration(rect, display=0)` / `load_calibration() -> (Rect, int) | None`。保存先はコンストラクタ注入。
- **エラー処理**: ファイル未存在は `None`（例外にしない）。破損 JSON は上位に伝播。
- **テスト観点**: 保存→読込のラウンドトリップ、未存在時 `None`。

## page_detector
- **責務**: 画像差分による「同一ページ判定」「安定判定」。純粋ロジック。
- **契約**: `difference_ratio(a, b) -> float(0..1)` / `is_same_page(a, b) -> bool` / `is_stable(frames) -> bool`。閾値はコンストラクタ注入。
- **設計**: 64×64 グレースケール縮小の平均絶対差 /255 を差分比率とする。安定は直近 2 フレーム一致で真。終端の「連続一致」判定自体は Orchestrator が担う（本モジュールは単発判定に徹する）。
- **テスト観点**: 同一→same、白黒→not same かつ比率≈1.0、直近 2 一致→stable。

## image_optimizer
- **責務**: 画像最適化（縮小/モノクロ/JPEG）と縮小に伴う bbox 写像。
- **契約**: `optimize(img, cfg) -> (img, scale)` / `to_jpeg_bytes(img, quality) -> bytes` / モジュール関数 `scale_bbox(rect, factor) -> Rect`。
- **設計**: `max_width` 超過時のみ縮小し倍率を返す（拡大しない）。無効時は原画像・倍率 1.0。
- **テスト観点**: 無効時同一・1.0、縮小と倍率、grayscale モード変換、閾値以下で非拡大、`scale_bbox` の倍率適用。

## ocr/base（OcrEngine 抽象 + FakeOcrEngine）
- **責務**: OCR を抽象化し差し替え可能にする。テスト用に台本を返す Fake を提供。
- **契約**: 抽象 `recognize(image, mode) -> OcrResult`。`FakeOcrEngine(result)` は与えた結果を返す。
- **テスト観点**: 抽象は直接インスタンス化不可、Fake の返却。

## ocr/apple_vision（AppleVisionEngine）
- **責務**: `ocrmac`(Apple Vision) を `OcrEngine` に適合。既定言語は日本語優先、縦書きは Vision が自動処理。
- **契約**: `recognize(image, mode) -> OcrResult`。純粋関数 `normalized_to_rect(bbox, img_w, img_h) -> Rect`（正規化・左下原点 → 内部標準）。
- **設計**: `ocrmac` は遅延 import（非 macOS での import 失敗回避）。座標変換のみ単体テスト、実 OCR は手動 E2E。
- **エラー処理**: OCR 失敗語はスキップまたは低信頼度として扱い、ページ処理は継続。
- **テスト観点**: `normalized_to_rect` の Y 反転・スケール（既知入力→期待 Rect）。

## pdf_writer
- **責務**: ページごとに画像を表示層、OCR テキストを不可視層に重ねて追記し、メタデータを付けて保存。
- **契約**: `add_page(image_bytes, image_size, result: OcrResult)` / `finalize(title, author)`。
- **設計**: 日本語は組込み CJK フォントを使用。挿入語が抽出できない場合は TextWriter/Font 方式へ切替（抽出可能となる方式を採用）。
- **エラー処理**: 保存先ディレクトリを生成。書き込み失敗は上位へ伝播しチェックポイントで再開可能に。
- **テスト観点**: 保存後に不可視テキストが `get_text` で抽出できる、メタ Title 設定、複数ページ追記。

## checkpoint
- **責務**: 追記済みページ数・出力先を記録し再開位置を返す。
- **契約**: `pages_done() -> int` / `output_pdf() -> str|None` / `record(page_number, output_pdf)` / `clear()`。
- **テスト観点**: 新規 0、record 後に別インスタンスで再開値、clear で消去。

## screen_capturer（外部境界）
- **責務**: 保存済み矩形（グローバル座標＝サブディスプレイ対応）をキャプチャし PIL 画像を返す。
- **契約**: `capture(rect) -> Image`。純粋関数 `build_screencapture_command(rect, path) -> list[str]`。
- **設計**: コマンド組み立てを純粋関数に分離しテスト。実行と一時ファイル管理は薄く。
- **エラー処理**: `screencapture` 非ゼロ終了は例外。権限未許可は上位で判別し警告。
- **テスト観点**: コマンドに領域・出力パスを含む、subprocess モックで画像返却。実キャプチャは手動 E2E。

## window_controller（外部境界）
- **責務**: Kindle の前面化と、ページ送り（キー送出/クリック、方向対応）。
- **契約**: `activate()` / `turn_page(method, direction, click_point)` / 純粋関数 `key_code_for(direction) -> int`（NEXT=124 →、PREV=123 ←）。
- **エラー処理**: CLICK で `click_point` 未指定は `ValueError`。外部ツール失敗は例外。
- **テスト観点**: キーコード対応、method 分岐（osascript/cliclick）と引数、click_point 欠如エラー。実操作は手動 E2E。

## calibrator
- **責務**: 矩形の妥当性検証後に ConfigStore へ保存。
- **契約**: `calibrate(rect, display=0)` / 例外 `InvalidRectError`。
- **テスト観点**: 正常保存、幅/高さ 0 以下で `InvalidRectError`。

## orchestrator
- **責務**: 依存注入された各モジュールでパイプライン（`pipeline-and-states.md`）を回す。
- **契約**: コンストラクタで `capturer / detector / ocr / optimizer / pdf / window / checkpoint / rect / stop_after` を受け取り、`run(config: RunConfig)` を実行。
- **依存が満たすメソッド契約**: `capturer.capture(rect)` / `detector.is_same_page(a,b)` / `ocr.recognize(img,mode)` / `optimizer.optimize(img,cfg)`・`to_jpeg_bytes(img,q)` / `pdf.add_page(bytes,size,result)`・`finalize(title,author)` / `window.turn_page(method,direction,point)` / `checkpoint.record(n,path)`・`pages_done()`。
- **テスト観点**: N ユニークページ後に終端で停止し finalize、終端が来なくても max_pages で停止、（任意）重複非追記・最適化時の bbox 写像。

## cli
- **責務**: `calibrate`（矩形保存）・`run`（設定組み立て → 具象を結線して Orchestrator 起動）。
- **契約（オプション）**: `../tech/data-contracts.md` および PRD 準拠。`run` はキャリブレーション未設定で明示エラー・非ゼロ終了。
- **テスト観点**: calibrate 保存、run 未設定エラー、run が Orchestrator を 1 回起動（Orchestrator はモック）。
