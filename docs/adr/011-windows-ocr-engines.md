# ADR-011: Windows OCR エンジンの横書き/縦書き分割（winocr + yomitoku）

- ステータス: 採用済み
- 日付: 2026-07-12
- 影響: ADR-001（OCR エンジン選定）・ADR-006（縦書き完全対応）の Windows 版対応

## 背景

Windows 版でも縦書き（右綴じ）和書への完全対応が必須要件。macOS では Apple Vision（横書き）
/ LiveText（縦書き）の分割（ADR-001・ADR-006）を採用しており、Vision は縦書き日本語文の
認識で実測 0 件（空 OCR）だったことが LiveText 併用の根拠になっている。Windows の標準 OCR
である Windows.Media.Ocr（`winocr` 経由）についても、縦書き日本語文の読み順対応は未検証
だが、Vision と同様の制約が推定される（実機検証対象）。したがって macOS と同型の分割戦略を
Windows でも採用し、縦書き専用の OCR エンジンを別途用意する必要がある。

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| winocr 単独（横書き/縦書き共通） | 依存が 1 つで済む。Windows OS に標準搭載で追加インストール不要 | 縦書き対応が未検証（Vision と同型の制約が疑われる）。読み順対応の保証がない |
| Tesseract + `jpn_vert` | OSS・オフライン完結。縦書き用の学習済み言語データが存在する | 精度が winocr/yomitoku に劣る傾向。学習データ管理の運用コストが mac 版で Tesseract を不採用とした判断（ADR-001）と同じ形で残る |
| RapidOCR | 軽量・ONNX ベースで高速 | 縦書き日本語への専用最適化がなく、bbox 取得可否・読み順の保証が薄い |
| manga-ocr | 縦書き日本語（特に漫画の吹き出し）に強い | **bbox を返さない**（認識テキストのみ）。検索可能 PDF のテキスト層配置に bbox が必須（data-contracts §1）のため単体では成立しない |
| winocr（横書き）+ yomitoku（縦書き）分割（採用） | mac 版と同型の分割（横書き=OS標準 OCR、縦書き=専用エンジン）。yomitoku は日本語文書解析特化で bbox（quad）・信頼度スコアの両方を取得可能 | yomitoku は torch 依存で重量（torch 込みで数 GB）。CC BY-NC-SA（商用利用不可）。2 エンジン運用の分岐が増える |

## 決定

**winocr（HORIZONTAL）+ yomitoku（VERTICAL）分割**を採用する。ADR-001 の
Apple Vision（HORIZONTAL）/ LiveText（VERTICAL）分割、ADR-006 の縦書き完全対応の
Windows 版対応にあたる構造。

### エンジン選択の対応関係

| macOS（ADR-001/006） | Windows（本 ADR） |
|---|---|
| Vision framework（HORIZONTAL 既定） | winocr / Windows.Media.Ocr（HORIZONTAL） |
| LiveText（VERTICAL、`framework="livetext", unit="line"`） | yomitoku（VERTICAL、日本語文書解析特化モデル） |
| `ocr/apple_vision.AppleVisionEngine` | `ocr/windows_ocr.WindowsOcrEngine` |
| `sort_reading_order`（読み順ソート、両者共通） | 同左（`ocr/reading_order.py` へ抽出し共有） |

## 理由

- **winocr の confidence 非提供**: Windows.Media.Ocr は単語ごとの信頼度スコアを公開しない
  ため、`winocr_lines_to_words` は `OcrWord.confidence` を常に **1.0 固定**とする
  （信頼度を提供する Apple Vision とは対照的）。
- **winocr==0.0.15 の言語パック未導入時エラーの実測**: 言語パック未導入時、winocr は
  プレーンな `AssertionError` を送出する。このメッセージは**リクエストした言語に関わらず
  常に "en-US" の導入を提案する固定文字列**（winocr 自身の実装上の癖: `recognize_bytes`
  内の `assert ..., cmd` の `cmd` がリクエスト言語で変化しない定数のため）。このメッセージを
  そのままユーザーに見せると誤解を招くため、`_recognize_winocr_raw` はこの
  `AssertionError` を中継せず、**実際にリクエストした言語向け**の `Add-WindowsCapability`
  ガイダンスを持つ独自の `RuntimeError` に変換する。
- **yomitoku のライセンスと依存重量**: yomitoku は **CC BY-NC-SA 4.0**（私的利用は可、
  商用利用は不可）。本アプリは私的アーカイブ専用のため利用条件を満たす。一方で torch 依存
  （CPU 版でも数百 MB〜数 GB）が重いため、既定の `uv sync` には含めず、optional extra
  **`vertical-win`** として分離する（縦書きを使うユーザーのみ
  `uv sync --extra vertical-win` を実行）。
- **yomitoku の `device` 明示**: yomitoku 本体のソース（`ocr.py`）を確認したところ、
  `OCR(device=..., ...)` コンストラクタの**既定値は `"cuda"`** である。本アプリが前提とする
  Windows 環境は PyPI 既定の torch wheel（CUDA 非搭載を前提とした CPU 運用）であるため、
  既定のまま呼び出すと CUDA 非搭載機で失敗する。したがって `_recognize_yomitoku_raw` は
  **`device="cpu"` を明示的に渡す**。

## 結果（影響）

- `ocr/windows_ocr.WindowsOcrEngine.recognize(image, mode)`: `VERTICAL` → yomitoku、
  それ以外 → winocr へディスパッチ。両者とも `ocr/reading_order.sort_reading_order`
  （mac/win 共有）を通してから返す。
- yomitoku の解析器インスタンス（`OCR(device="cpu")`）はモジュールレベルでキャッシュする
  （モデルロードが高コストなため、初回の VERTICAL 認識時のみ構築し以降再利用）。
- `platform_factory.create_ocr_engine("windows", mode)` は `mode == VERTICAL` の場合、
  Kindle ウィンドウを操作する前に `importlib.util.find_spec("yomitoku")` で導入有無を
  プリフライトし、未導入なら CLI 起動時点で `ValueError`（`uv sync --extra vertical-win`
  を促すメッセージ）を送出する（Kindle を実際に動かす前に fail fast）。
- ja OCR 言語パックの確認は `winocr.OcrEngine.available_recognizer_languages`
  （管理者権限不要）で可能。未導入時は管理者権限の PowerShell で
  `Add-WindowsCapability -Online -Name "Language.OCR~~~ja-JP~0.0.1.0"` を実行する
  （`docs/operations/setup-and-usage.md` 「Windows (Kindle for PC)」節参照）。

## 実機検証（2026-07-12）

Microsoft Store 版 "Amazon Kindle: Reading App" を用いた実機検証で、winocr（横書き）・
yomitoku（縦書き）の両パスの動作を確認した。

- **winocr（横書き）**: 実際にレンダリングされた日本語ページを単語単位 bbox 付きで正しく
  認識。ja 言語パックは検証機に導入済み（`available_recognizer_languages == ['en-US', 'ja']`）。
- **yomitoku（縦書き）**: 右→左の正しい読み順で一貫したテキストを認識。**CPU 実測で約 40
  秒/ページ**（初回はモデル初期化を含み約 77 秒）。使用した torch は **2.13.0+cpu**。
  縦書きの書籍を CPU のみで大量ページ処理する場合、この速度が実務上の制約になる点に注意
  （GPU/CUDA があれば高速化の余地があるが、本アプリの既定構成では未検証）。
- エンドツーエンドで `run --mode vertical` による 3 ページ PDF 生成を確認し、本文ページの
  抽出文字数（1358/1255 文字）・読み順とも正常だった（詳細は ADR-010「実機検証結果」節）。

## 例外

- yomitoku の実際の縦書き認識精度・列の右→左順序は 2026-07-12 の実機検証で確認済み
  （上記「実機検証」節）。CPU 実測で約 40 秒/ページと低速なため、長編の縦書き書籍を CPU
  のみで処理する場合は所要時間に注意（運用上の注意は
  `docs/operations/setup-and-usage.md` 「Windows (Kindle for PC)」節を参照）。
- winocr での日本語横書き認識は、開発機・実機検証の両方で実際に動作確認済み。

## 追加決定: 縦書き認識モデルの既定を parseq-small へ（2026-07-13）

### 背景

実機検証で確認した yomitoku の CPU 実測 約40秒/ページ（本 ADR「実機検証」節）は、
長編の縦書き書籍を通しでスキャンする実運用には遅すぎる。ページ内訳を計測すると
TextDetector が約3秒、TextRecognizer が約40秒と、認識器（recognizer）側がボトルネック
だったため、text_recognizer のモデルだけを差し替える案を検討した。

### 検討した選択肢

| 選択肢 | ベンチ結果 | 却下/採用理由 |
|--------|-----------|---------------|
| parseq-large-v4_1 継続（yomitoku既定） | TextRecognizer 約40秒/ページ | 精度は高いが実務上遅すぎる |
| **parseq-small（採用）** | TextRecognizer 約2秒/ページ（合計約5秒/ページ、約8倍高速化）。34行の本文ページで精度は互角（parseq-smallが39歳/6000万人/蛮族/ピウスを正しく認識・parseq-large-v4_1が誤り、逆に五賢帝/瞑想/軍隊はparseq-large-v4_1が正しくparseq-smallが誤り、という双方向の誤り） | 速度と精度のバランスが最良。既定に採用 |
| parseq-tiny（yomitoku公式 `--lite`） | 検証したところ致命的破綻 | `max_label_length=50` により縦書き特有の長い行（約60文字）が途中で切り捨てられる。却下 |
| text_detector の ONNX 化（`infer_onnx=True`） | 検証したところ変換失敗 | この torch/onnx 構成では `torch.onnx` の version_converter が `RuntimeError: No Adapter To Version 17 for Resize` を送出し変換不能。加えて `PYTHONUTF8=1` 未設定時は torch の詳細出力で `cp932` の `UnicodeEncodeError` も発生。却下 |

### 決定

`WindowsOcrEngine` の VERTICAL 認識モデルの既定を **speed（parseq-small）** とする。
旧来の高精度モデル（parseq-large-v4_1）が必要な場合は CLI の `run --ocr-quality accuracy`
で明示的にオプトインできるようにする（`--ocr-quality` 未指定時は既定で speed）。
マッピングは `ocr/windows_ocr._VERTICAL_RECOGNIZER_MODELS = {"speed": "parseq-small",
"accuracy": "parseq-large-v4_1"}` として実装し、`platform_factory.create_ocr_engine`
の `quality` 引数（"speed"/"accuracy"）経由で選択する。macOS（Apple Vision/LiveText）
には対応する速度/精度の切り替え機構が無いため `quality` は無視される。

### 結果（影響）

- 縦書き OCR が約8倍高速化（約40秒/ページ → 約5秒/ページ）し、長編書籍のスキャンが
  実用的な所要時間に収まるようになった。
- 精度はモデル間でほぼ互角だが、誤り方（どの行を誤認識するか）が異なる。高精度が
  必要な用途（誤字を最小化したい等）では `--ocr-quality accuracy` で旧モデルに切り替え可能。
- yomitoku の解析器キャッシュはモデル名ごとの辞書（`_yomitoku_analyzers: dict`）に変更。
  プロセス内で speed/accuracy を切り替えても、モデルごとに1回だけロードし正しいインスタンス
  を返す（旧: モデル名を区別しない単一スロットキャッシュだった）。

## 参考資料

- ADR-001（OCR エンジンに Apple Vision を採用）
- ADR-006（右綴じ縦書き和書の完全対応）
- ADR-010（Windows プラットフォーム分離アーキテクチャ）
- `docs/operations/setup-and-usage.md` 「Windows (Kindle for PC)」節
