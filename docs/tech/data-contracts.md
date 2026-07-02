# 技術文書: データ契約・座標系・永続化スキーマ

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-02

本書はモジュール間で共有する**型（データ契約）**、**座標系規約**、
**永続化ファイルのスキーマ**の正本。各設計書はここで定義した名称・規約を参照する。
実装コードは掲載せず、フィールド表と契約で示す。

## 1. 座標系規約（最重要）

境界での取り違えを防ぐため、内部標準を一つに固定する。

- **内部標準**: 画像ピクセル座標・**左上原点**（x 右方向、y 下方向）。`Rect` はこの系で表す。
- 外部系との変換は専用関数に閉じ込め、他モジュールへ内部標準以外の座標を漏らさない。

| 外部系 | 原点・単位 | 変換責務 |
|--------|-----------|----------|
| `ocrmac`(Apple Vision) の bbox | 正規化(0〜1)・**左下原点** | `ocr/apple_vision.py` の変換関数が内部標準へ変換 |
| `screencapture -R` の領域指定 | 画面グローバル座標(pt)・左上原点 | `screen_capturer.py` が `Rect` から組み立て |
| PDF ページ座標(PyMuPDF) | pt・左上原点 | `pdf_writer.py` が内部標準の bbox を配置 |
| 画像最適化の縮小 | 倍率(新幅/元幅) | `image_optimizer.scale_bbox` が bbox を写像 |

> OCR は**最適化前の高精細画像**に対して実行し、その後に縮小倍率で bbox を写像してから
> PDF に配置する。これにより OCR 精度と出力サイズ削減を両立する。

## 2. データモデル（値の契約）

不変（イミュータブル）を基本とし、ロジックは持たせない。

### 列挙型
| 型 | 値 | 意味 |
|----|----|------|
| `PageMode` | `vertical` / `horizontal` | 縦書き / 横書き |
| `TurnMethod` | `key` / `click` | ページ送り手段 |
| `TurnDirection` | `next` / `prev` | 送り方向 |

### Rect
| フィールド | 型 | 説明 |
|-----------|----|------|
| x, y | int | 左上原点の座標（px、キャプチャ矩形では画面グローバル pt） |
| width, height | int | 幅・高さ（正の値のみ有効） |

### OcrWord
| フィールド | 型 | 説明 |
|-----------|----|------|
| text | str | 認識テキスト（語/行単位） |
| bbox | Rect | 画像ピクセル座標・左上原点 |
| confidence | float | 信頼度（0.0〜1.0） |

### OcrResult
| フィールド | 型 | 説明 |
|-----------|----|------|
| words | list[OcrWord] | 認識語の集合 |
| full_text（導出） | str | words のテキストを改行連結した全文 |

### OptimizeConfig
| フィールド | 型 | 既定 | 説明 |
|-----------|----|------|------|
| enabled | bool | false | 最適化の有効化 |
| max_width | int \| null | null | 縮小後の最大幅（超過時のみ縮小、拡大しない） |
| grayscale | bool | false | モノクロ化 |
| jpeg_quality | int | 80 | JPEG 品質（1〜100） |

### RunConfig
| フィールド | 型 | 既定 | 説明 |
|-----------|----|------|------|
| mode | PageMode | （必須） | 縦/横 |
| turn_method | TurnMethod | key | 送り手段 |
| turn_direction | TurnDirection | next | 送り方向 |
| title | str \| null | null | 書名（PDF メタ・ファイル名） |
| author | str \| null | null | 著者（PDF メタ） |
| output_dir | str | ./output | 出力先 |
| max_pages | int | 999 | 上限安全弁 |
| ocr | str | apple | OCR エンジン識別子 |
| optimize | OptimizeConfig | 無効 | 画像最適化設定 |

## 3. 永続化スキーマ

### キャリブレーション（`~/.config/kindle2pdf/calibration.json` 既定）
| キー | 型 | 説明 |
|------|----|------|
| rect | object{x,y,width,height:int} | 取り込み矩形（画面グローバル座標） |
| display | int | 対象ディスプレイ ID（0=主） |

最小例:
```json
{ "rect": { "x": 100, "y": 50, "width": 800, "height": 1200 }, "display": 0 }
```

### チェックポイント（`<output_dir>/.checkpoint.json`）
| キー | 型 | 説明 |
|------|----|------|
| pages_done | int | 追記済みページ数（再開位置） |
| output_pdf | str | 出力 PDF パス |

最小例:
```json
{ "pages_done": 42, "output_pdf": "output/book.pdf" }
```

## 4. 出力ファイル規約

| 項目 | 規約 |
|------|------|
| ファイル名 | `{title}.pdf`（title 未指定時 `book.pdf`）。衝突時は連番/日付を付与 |
| 出力先 | `--output-dir`（既定 `./output/`） |
| PDF メタ | Title/Author を埋め込む |
| 表示層 | キャプチャ画像（最適化適用後） |
| テキスト層 | OCR 語を bbox 位置に不可視（render_mode=不可視）で重ねる |
