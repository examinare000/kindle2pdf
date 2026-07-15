# kindle2pdf

Kindle for Mac / Kindle for PC で開いた書籍を自動でページ送りしながら画面キャプチャし、
OCR（macOS: Apple Vision・Windows: winocr/yomitoku・オプション: NDLOCR-Lite外部CLI・両OS対応）して
**検索可能 PDF（原本画像 + 不可視テキスト層）**として保存する、macOS/Windows 対応の私的アーカイブ CLI。
生成した PDF は全文検索・引用・AI サービス（NotebookLM 等）への読み込みに使える。

> **利用上の前提**: 対象は自分が正規購入・所有する書籍の私的複製のみ。生成物の配布・
> 共有は行わない。本アプリは画面表示のキャプチャのみを行い、DRM 解除は行わない。
> 全処理はローカル完結で、書籍内容を外部送信しない。

## 主な機能

- **自動ページ送り** — キー送出（左/右矢印は mode が自動決定）または指定座標クリックで読み進める/戻す
- **書籍の綴じ方向対応** — vertical（右綴じ縦書き日本語）/ horizontal（左綴じ横書き）を指定。
  キー選択・OCR エンジン・PDF テキスト配置が自動最適化
- **安定待ちキャプチャ** — ページめくりアニメーションの完了を差分検出で待ってから取り込む
- **終端自動検出** — 同一ページが連続 `--stop-after` 回（既定 2）続いたら巻末とみなし停止。
  `--max-pages`（既定 999）の安全弁付き
- **日本語 OCR（縦書き対応）** — `--ocr` で OCR エンジン選択（既定は OS 自動選択: macOS→`apple`・Apple Vision /
  Windows→`windows`・winocr/yomitoku、オプション: `ndl`・NDLOCR-Lite 外部CLI・両OS対応）。
  mode に応じて自動最適化（`--mode vertical` で縦書き対応・macOS Sonoma以降必須）。
  読み順ソート（水平は上→下・左→右、縦は右列→左列→列内上→下）で全文品質確保
- **検索可能 PDF** — 原本画像を表示層に、OCR テキストを「px→pt 倍率」で不可視層に重ねてページ追記。
  縦列は rotate=270・正確な文字ピッチで配置し検索可能化。Title/Author メタデータ埋め込み
- **中断復帰** — ページごとに増分保存＋チェックポイント記録。同じ出力先・同じ書名で
  再実行すると途中から追記再開（完了時にチェックポイントは自動削除）
- **画像最適化（既定で有効）** — 表示層を既定で JPEG 圧縮（q80・カラー）しファイルサイズを抑制。
  検索性は不可視テキスト層が担保する。`--no-optimize` でロスレス PNG に戻せる（縮小・グレースケールも任意指定可。テキスト層座標は不変）
- **既存 PDF の圧縮（`compact`）** — 生成済み PDF をゴミ除去＋画像再エンコードで縮小（再取得不要。1476MB→59MB 実績）

## 動作要件

| 項目 | macOS | Windows |
|------|-------|---------|
| OS | macOS 11 以上。縦書き対応（`--mode vertical`）には **macOS Sonoma（14）以降**が必須（LiveText 要件） | Windows 11 |
| 対象アプリ | Kindle for Mac | Kindle for PC 2.x / Microsoft Store 版 Amazon Kindle アプリ（両方とも `Kindle.exe` の通常 Win32 ウィンドウで同一検出、実機検証済み） |
| Python | 3.12 以上 | 3.12 以上 |
| パッケージ管理 | [uv](https://docs.astral.sh/uv/) | [uv](https://docs.astral.sh/uv/) |
| OCR エンジン | Apple Vision（横書き）/ LiveText（縦書き）。オプション: NDLOCR-Lite（`--ocr ndl`、別途導入必須） | winocr（横書き）/ yomitoku（縦書き。既定 `--ocr-quality speed` で CPU 実測約 5 秒/ページ、`--ocr-quality accuracy` で旧モデルに切替可能・約 40 秒/ページ）。オプション: NDLOCR-Lite（`--ocr ndl`、別途導入必須） |
| 外部ツール | `cliclick`（クリック送り `--turn click` を使う場合のみ。`brew install cliclick`）。NDLOCR-Lite を使う場合: `uv tool install git+https://github.com/ndl-lab/ndlocr-lite` | NDLOCR-Lite を使う場合: `uv tool install git+https://github.com/ndl-lab/ndlocr-lite` |
| 権限 | 実行元ターミナルに **画面収録**（Quartz ネイティブキャプチャ用）と **アクセシビリティ**（キー送出/クリック）を許可（TCC） | 不要（Windows には TCC 相当のプリフライト確認機構がない） |
| 追加要件 | — | 日本語 OCR 言語パック（`Add-WindowsCapability`。詳細は運用文書）。縦書きは `--extra vertical-win`（torch 込みで数 GB）。`--title` の明示指定を推奨（詳細は運用文書） |
| calibrate | 必須（座標を手軽に計測する手段がある: `Cmd+Shift+4` ドラッグ表示） | **不要**（ウィンドウから自動導出、上部メニューバー＋下部ページ番号バーを除外、DPI追従）。カスタム領域で上書きしたい場合は従来どおり `calibrate` も利用可能 |

## 使い方

```bash
# 依存導入
uv sync

# 1. Kindle for Mac で書籍を開き、本文領域の座標を確認（Cmd+Shift+4 のドラッグ表示で計測）
#    計測した矩形をキャリブレーションとして保存（~/.config/kindle2pdf/calibration.json）
uv run kindle2pdf calibrate --rect "x,y,width,height"

# 2. 自動キャプチャ → OCR → PDF 生成（縦書き書籍の例、macOS Sonoma以降で実行）
#    Apple Vision（既定）を使用
uv run kindle2pdf run --mode vertical --title "書名"

# 3. NDLOCR-Lite を使用する場合（別途導入が必要）
#    uv tool install git+https://github.com/ndl-lab/ndlocr-lite
#    を実行してから：
uv run kindle2pdf run --mode vertical --title "書名" --ocr ndl
```

出力は `./output/<書名>.pdf`。実行中は Kindle を前面のまま放置し、ウィンドウを
移動・リサイズしないこと。前面喪失は自動検知・一時停止・自動再開するようになった
（ダイアログ検知は未実装）。完成後は PDF ビューアで日本語（縦書き含む）の検索・選択で動作を確認してください。

### `run` の主なオプション

| オプション | 既定 | 意味 |
|-----------|------|------|
| `--mode vertical\|horizontal` | （必須） | 書籍の綴じ方向（vertical=右綴じ縦書き・次で左矢印 / horizontal=左綴じ横書き・次で右矢印）。macOS Sonoma 以降が vertical に必須 |
| `--ocr apple\|windows\|ndl` | OS自動選択 | OCR エンジン選択（`apple`=Apple Vision・macOS専用 / `windows`=winocr/yomitoku・Windows専用 / `ndl`=NDLOCR-Lite・macOS/Windows両対応・別途導入必須）。NDLOCR-Lite は 1 ページあたり数秒のオーバーヘッド |
| `--turn key\|click` | `key` | ページ送り手段（click は `cliclick` が必要） |
| `--turn-direction next\|prev` | `next` | 送り論理方向（next=読み進める / prev=読み戻す。物理矢印キーは mode が自動決定） |
| `--click-point "x,y"` | — | クリック送りの座標（`--turn click` 時は必須） |
| `--title` / `--author` | — | PDF メタ・ファイル名（title 省略時は Kindle ウィンドウタイトルから取得、失敗時 `book`） |
| `--output-dir` | `./output` | 出力先ディレクトリ |
| `--stop-after` | `2` | 終端確定までの連続同一ページ回数 |
| `--diff-threshold` | `0.02` | 同一ページ判定のタイル最大差分しきい値（0.0–1.0）。旧バージョンで手動調整した場合は再検証推奨 |
| `--max-pages` | `999` | 最大キャプチャページ数（再開を跨ぐ累積の安全弁） |
| `--focus-timeout` | `60` | Kindle 前面喪失時の自動復帰待機時間（秒）。超過で中止、checkpoint 保持 |
| `--optimize` / `--no-optimize` / `--max-width` / `--grayscale` / `--jpeg-quality` | 有効 / — / — / 無効 / `80` | 画像最適化（既定で JPEG q80・カラー圧縮。`--no-optimize` でロスレス PNG） |
| `--drop-last-page` / `--keep-last-page` | 破棄 | 書籍末尾の奥付ページをスキャン後に破棄（自然終了到達時のみ・残り2ページ以上時）。奥付が無い書籍/部分スキャンは `--keep-last-page` |

奥付破棄は end-of-book 自然終了時のみ発火し、`--max-pages` による打ち切りでは無効（本文の途中で終わった run の最終ページは奥付ではないため）。

### OCR エンジンの比較（NDLOCR-Lite 評価用）

`scripts/compare_ocr.py` を使い、同じページ画像セットで複数 OCR エンジンの認識結果・処理時間を並記比較できます。
NDLOCR-Lite の導入後、試用・評価する場合に有用です。

```bash
# ページ画像が保存されたディレクトリで両エンジンを実行
uv run python scripts/compare_ocr.py /path/to/images --mode vertical
```

出力: 各ページについて、Apple Vision と NDLOCR-Lite（導入済みの場合）の認識テキスト・処理時間を並記。
一方のエンジンが未導入の場合は、利用可能なエンジンのみで比較を続行します。

### `compact` で既存 PDF を圧縮

生成済み PDF を Kindle から再取得することなく、ゴミ除去と画像再エンコードで圧縮する。
1476MB の PDF を 59MB に圧縮するなどの効果が期待できる。

```bash
uv run kindle2pdf compact output/book.pdf --jpeg-quality 70 --max-width 800
```

詳細は [`docs/operations/setup-and-usage.md`](docs/operations/setup-and-usage.md) の「compact コマンド」節を参照。

---

その他の権限設定・運用上の注意・トラブルシューティングの詳細は
[`docs/operations/setup-and-usage.md`](docs/operations/setup-and-usage.md) を参照。

## 仕組み

キャプチャ（macOS: Quartz ネイティブ、～21ms/回 / Windows: mss）→ 安定待ち → 差分判定（重複破棄/終端検出）→ 
ページ送り（先行発行、以下と並列実行）/ OCR → 画像最適化 → PDF 追記（増分保存）→ 
チェックポイント記録、を 1 ページずつ回す ストリーミング型パイプライン。
ページめくりアニメーション中に OCR/encode が並列実行される（先行ページ送り）。
中間画像を溜めず、クラッシュしても追記済みページを失わない。設計の全体像は 
[`docs/design/architecture.md`](docs/design/architecture.md)、決定の経緯は [`docs/adr/`](docs/adr/) を参照。

## 開発

```bash
uv run pytest   # テスト（Windows: 378 passed / 2 skipped。skip 2 件は macOS 専用モジュール）
```

- ドキュメント索引: [`docs/README.md`](docs/README.md)（PRD / 設計 / ADR / データ契約 / 運用）
- 実装は `src/kindle2pdf/`。OS 境界（macOS: Quartz / osascript / cliclick / ocrmac、
  Windows: mss / ctypes(user32・dwmapi) / winocr / yomitoku）を分離し、ロジックは
  依存注入で単体テスト可能にしている

### エージェント指示書（開発環境メモ）

本リポジトリは agentDevTemplate を基盤にしており、エージェント指示書
（`agent-rules/` / `CLAUDE.md` / `AGENT.md` / `GEMINI.md` / `.claude/agents` /
`.claude/hooks` / 共通 `scripts/`）はテンプレート実体への symlink で参照している。
clone 直後や symlink 切れ時は agentDevTemplate を配置して修復する:

```bash
AGENT_RULES_SRC="<agentDevTemplate>/agent-rules" bash scripts/setup-agent-rules.sh
```
