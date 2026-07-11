# 技術文書: データ契約・座標系・永続化スキーマ

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-07

本書はモジュール間で共有する**型（データ契約）**、**座標系規約**、
**永続化ファイルのスキーマ**の正本。各設計書はここで定義した名称・規約を参照する。
実装コードは掲載せず、フィールド表と契約で示す。

## 1. 座標系規約（最重要）

境界での取り違えを防ぐため、**2 つの座標系を型で区別**する。単一の型に pt/px を兼用させない。

| 型 | 単位・原点 | 用途 |
|----|-----------|------|
| `ScreenRegion` | 画面グローバル座標・**ポイント(pt)**・左上原点 | キャリブレーション矩形、キャプチャ領域、クリック座標 |
| `Rect` | 画像ピクセル座標・**ピクセル(px)**・左上原点 | OCR の bbox、画像内ジオメトリ（内部標準） |

### Retina（backing scale）の扱い
- キャリブレーションで測る領域は **pt**（`Cmd+Shift+4` が報告する値）。
- Quartz `CGDisplayCreateImageForRect` が返す画像の実寸は **px**。Retina では `px = pt × backing_scale`（2 倍等）。
  backing_scale は仮定せず、`backing_scale = image_px_width / region_pt_width` として実測から導く。
  Quartz が返す pixel 寸法が実際の backing scale を反映している（OS が自動的に対応）。
- **PDF ページサイズは pt（= キャリブレーション領域の pt 寸法）で作る**。これにより
  backing scale の異なる書籍間でもページの物理寸法が一貫し、非現実的な巨大ページを防ぐ。

### 外部系との変換責務
| 外部系 | 変換責務 |
|--------|----------|
| `ocrmac` の bbox（正規化 0〜1・左下原点） | `ocr/apple_vision.py` が `Rect`（px・左上原点）へ変換 |
| Quartz `CGDisplayCreateImageForRect` | `screen_capturer.py` が `ScreenRegion`(pt・グローバル) をディスプレイローカル矩形に変換し、raw BGRA ピクセル列を PIL RGB に変換 |
| PDF ページ（pt・左上原点） | `pdf_writer.py` が「OCR 画像 px → ページ pt」の倍率で bbox を配置 |

### テキスト層の座標写像（確定仕様）
- OCR は**最適化前の高精細 px 画像**に対して実行し、bbox は px（`Rect`）で得る。
- PDF ページは pt。テキスト配置の倍率は `s = page_pt_width / ocr_image_px_width`（縦も同様）。
  各 bbox・フォントサイズに `s` を掛けて配置する。丸めで幅/高さ/フォントが 0 にならないよう
  **最小 1pt にクランプ**する。
- **丸め規約**: 座標の正規化→px 変換（`normalized_to_rect`）および px→pt 変換は
  **round（最近傍）** を用いる。`int()` 切り捨ては浮動小数の二進誤差（例 `1.0-0.8-0.1=9.999…`）で
  1px 欠落しうるため。正の寸法が要る箇所は round 後に最小 1 へクランプする。
- **画像最適化（縮小/モノクロ/JPEG）はテキスト層の座標に影響しない**。最適化は
  「ページに敷く画像ラスタの解像度・容量」だけを変える（ページ pt もテキスト bbox も不変）。
  したがって最適化に伴う bbox 再写像は不要（旧仕様の `scale_bbox` は廃止）。

## 2. データモデル（値の契約）

ロジックは持たせない。不変性は種別で使い分ける:
- **幾何・値型**（`ScreenRegion` / `Rect` / `OcrWord`）は `frozen`（不変）。取り違え・誤変更を防ぐ。
- **集約・設定型**（`OcrResult` / `OptimizeConfig` / `RunConfig`）は通常の dataclass（可変）。
  CLI が組み立てて受け渡す用途で、生成後に破壊的変更はしない運用とする（frozen は必須としない）。

### 列挙型
| 型 | 値 | 意味 |
|----|----|------|
| `PageMode` | `vertical` / `horizontal` | 縦書き / 横書き |
| `TurnMethod` | `key` / `click` | ページ送り手段 |
| `TurnDirection` | `next` / `prev` | 送り方向 |

### ScreenRegion（pt・グローバル・左上原点）
| フィールド | 型 | 説明 |
|-----------|----|------|
| x, y | int | 画面グローバル座標（pt） |
| width, height | int | 幅・高さ（pt、正の値のみ有効） |

### Rect（px・左上原点）
| フィールド | 型 | 説明 |
|-----------|----|------|
| x, y | int | 画像ピクセル座標（px） |
| width, height | int | 幅・高さ（px、正の値のみ有効） |

### OcrWord / OcrResult
| 型 | フィールド | 説明 |
|----|-----------|------|
| OcrWord | text: str | 認識テキスト。HORIZONTAL では語/行単位、VERTICAL（LiveText）では 1 列分の文字群 |
| OcrWord | bbox: Rect | 画像ピクセル座標・左上原点。VERTICAL では列（縦長 bbox） |
| OcrWord | confidence: float | 信頼度（0.0〜1.0）。VERTICAL（LiveText）では常に 1.0 |
| OcrResult | words: list[OcrWord] | 認識語（**読み順にソート済み**：HORIZONTAL は上→下・左→右、VERTICAL は右列→左列→列内上→下） |
| OcrResult | full_text（導出） | words のテキストを改行連結した全文 |

### OptimizeConfig
| フィールド | 型 | 既定 | 説明 |
|-----------|----|------|------|
| enabled | bool | false | 最適化の有効化。**無効時はロスレス(PNG)で埋め込み**、非可逆圧縮しない |
| max_width | int \| null | null | 縮小後の最大幅 px（超過時のみ縮小、拡大しない） |
| grayscale | bool | false | モノクロ化 |
| jpeg_quality | int(1〜100) | 80 | JPEG 品質。`enabled=true` の時のみ適用 |

### RunConfig
| フィールド | 型 | 既定 | 説明 |
|-----------|----|------|------|
| mode | PageMode | （必須） | 書籍の綴じ方向（VERTICAL=右綴じ縦書き / HORIZONTAL=左綴じ横書き）。OCR バックエンド と物理キーコードも mode が決定する |
| turn_method | TurnMethod | key | ページ送り手段 |
| turn_direction | TurnDirection | next | ページ送り**論理方向**（next=読み進める / prev=読み戻す）。物理矢印キーは mode が自動決定（VERTICAL では next=左矢印、HORIZONTAL では next=右矢印） |
| click_point | (int,int) \| null | null | `turn_method=click` 時の送りクリック座標（pt・グローバル）。click 指定時は必須 |
| title | str \| null | null | 書名（PDF メタ・ファイル名） |
| author | str \| null | null | 著者（PDF メタ） |
| output_dir | str | ./output | 出力先 |
| max_pages | int(≥1) | 999 | 上限安全弁（**累積ページで判定**。§Orchestrator） |
| stop_after | int(≥1) | 2 | 同一ページが連続この回数で終端確定（fail-safe に 2） |
| diff_threshold | float(0〜1) | 0.02 | 同一ページ判定のタイル最大差分比率のしきい値。余白の大きいページでの本文変化の希釈を排除（ADR-009） |
| ocr | str | apple | OCR エンジン識別子 |
| optimize | OptimizeConfig | 無効 | 画像最適化設定 |
| focus_timeout_seconds | float(>0) | 60.0 | Kindle が前面に復帰するまで待つ最大秒数。超過すると中止し checkpoint を保持（再実行で追記再開） |

## 3. 永続化スキーマ

> 書き込みは**アトミック**に行う（一時ファイルへ書いてから `os.replace` でリネーム）。
> 途中終了によるファイル破損で復帰性（NFR-02）が壊れるのを防ぐ。

### キャリブレーション（`~/.config/kindle2pdf/calibration.json` 既定）
| キー | 型 | 説明 |
|------|----|------|
| region | object{x,y,width,height:int}（pt） | 取り込み領域（`ScreenRegion`） |
| display | int | 対象ディスプレイ ID（0=主） |

最小例:
```json
{ "region": { "x": 100, "y": 50, "width": 800, "height": 1200 }, "display": 0 }
```

### チェックポイント（`<output_dir>/.<title>.checkpoint.json`）

パスはサニタイズ済み書名でスコープする（同じ `--output-dir` で別の本を処理しても
前の本の再開状態を引き継がない）。処理が正常完了（`finalize`）した時点で**自動削除**される。

| キー | 型 | 説明 |
|------|----|------|
| pages_done | int | 追記済みページ数（再開位置） |
| output_pdf | str | 出力 PDF パス |
| last_page_sha | str \| null | 最後に追記したキャプチャ画像の SHA-256（再開時の最終ページ二重追記防止用） |
| in_flight_sha | str \| null（省略可） | 進行中ページの SHA-256。mark_in_flight() で設定、record() で消去。turn_page() 後クラッシュ検出用。未設定時は JSON から省略（旧形式ファイルとの互換性） |

最小例（新規実行時）:
```json
{ "pages_done": 42, "output_pdf": "output/book.pdf", "last_page_sha": "9f8e..." }
```

クラッシュ中の例（in_flight マーカがある）:
```json
{ "pages_done": 42, "output_pdf": "output/book.pdf", "last_page_sha": "9f8e...", "in_flight_sha": "a1b2..." }
```

## 4. 出力ファイル規約

| 項目 | 規約 |
|------|------|
| ファイル名 | `{title}.pdf`（title 未指定時 `book.pdf`）。**サニタイズ必須**（下記） |
| ファイル名サニタイズ | パス区切り(`/` `\` `:`)を `_` に置換、制御文字・NUL・先頭末尾空白を除去し、長さを 200 文字に制限。パストラバーサル(`..`)を除去。結果が空なら `book` にフォールバック |
| 既存の同名PDF | **再開（追記）として扱う**（`PdfWriter(resume=True)`）。別ファイルにしたい場合は `--output-dir` か `--title` を変える |
| 出力先 | `--output-dir`（既定 `./output/`） |
| PDF メタ | Title/Author を埋め込む |
| ページサイズ | pt（キャリブレーション領域の pt 寸法） |
| 表示層 | キャプチャ画像（`optimize` 無効時ロスレス、有効時は縮小/モノクロ/JPEG） |
| テキスト層 | OCR 語を「px→pt 倍率」で配置し不可視（render_mode=不可視）で重ねる |
| 永続化タイミング | ページ追記ごとにディスクへ確実に反映（増分保存）。§PdfWriter/Orchestrator |

## 5. CLI 入力検証（要旨）
- 数値は範囲検証（`jpeg_quality` 1〜100、`max_width`/`max_pages`/`stop_after` は正、`diff_threshold` 0〜1）。
- `--click-point` は `x,y`（pt）。`--turn click` 指定時は必須。
- `title` は §4 のサニタイズを適用してからファイル名・PDF メタに用いる。
