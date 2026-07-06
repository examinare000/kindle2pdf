# ADR-006: 右綴じ縦書き和書の完全対応

- ステータス: 採用済み
- 日付: 2026-07-06

## 背景

Kindle for Mac のコンテンツには縦書きの和書が多く含まれる。従来は `--turn-direction prev`（左矢印相当）でワークアラウンドしていたが、根本的に対応し、ページ送り・OCR・PDF 埋め込みを綴じ方向（右綴じ=縦書き）に最適化する。

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| 論理方向（next/prev）を mode に応じてキー物理値へ変換（採用） | 物理キーを mode が決定。API は論理的。ユーザー体験（`--turn-direction next` 常用）と実装（OCR/PDF は mode 知悉）が一致 | mode パラメータが各境界に伝播必要 |
| ユーザーが物理キーを指定（`--turn-direction left\|right`） | シンプル | 物理キーで思考させる。OCR/PDF も mode 対応が必要（避けられない） |
| Vision で縦書き対応（Vision 継続） | 統一 OCR で簡潔 | Vision の実測が 0 件（空 OCR）。行パラメータも不在で実装不可 |
| Vision でコンテンツ回転を補正 | — | 画像変形は座標系を破壊。座標系が全パイプラインの要（座標の正本は各領域で設定されている） |
| 文字単位での横方向挿入（回転なし） | — | 実測で検索不可。抽出 1144 字完全も search_for 全ヒット落ち（例: 「怪物企業の実力」「重要な意味がある」） |
| 列幅に由来する fontsize（列挿入、rotate=0） | 実装が簡潔 | グリフ送り超過でページ外クリップ。実測 968/1144 字欠落 |

## 決定

以下の 3 点でページ送り・OCR・PDF を統合対応:

### 1. ページ送り方向（window_controller）

論理方向 `next`/`prev` を `PageMode` に応じて物理キーへ変換:
- **VERTICAL（右綴じ）**: `next` → 左矢印（123）、`prev` → 右矢印（124）。
  読み進める（next）は絵面では右から左へ=左矢印。
- **HORIZONTAL（左綴じ）**: `next` → 右矢印（124）、`prev` → 左矢印（123）。従来通り。

`--turn-direction` はユーザーには論理方向として提示。CLI が `PageMode` とともに
`key_code_for(direction, mode)` へ渡し、実装が物理値を決める。

### 2. OCR エンジン選択（ocr/apple_vision）

- **VERTICAL**: `ocrmac` の LiveText バックエンド（`framework="livetext", unit="line"`）。
  実測で 33 列・全列縦長 bbox・正しい読み順（右列→左列）で完全認識（1 ページ見開き全文）。
  **macOS Sonoma 以降必須**（それ以前は ocrmac が ImportError）。
- **HORIZONTAL**: Vision framework（従来通り）。

**根拠**: Vision での実測が 0 件（縦書き本文見開き 0 文字）。
LiveText のみが正確（列幅 bbox・読み順ソート後に全文完全抽出+検索可能）。

### 3. PDF テキスト層埋め込み（pdf_writer）

VERTICAL かつ bbox が縦長（height > width）かつ 2 文字以上（列判定）の場合:
- **rotate=270**: 文字が上から下へ流れるように配置。
- **fontsize = 列高（pt）÷ 文字数**: グリフピッチが実列幅と一致。
- **origin = (x, y)**: bbox の左上コーナー（rotate=270 下でグリフが +x 方向に伸びるため、水平配置と同じ規約）。

**根拠**: PoC 実測で以下を確認:
- 文字単位横挿入（rotate=0、fontsize=列幅由来）: 検索不可・抽出 1144 字中 968 字欠落（グリフ送り超過でページ外クリップ）。
- 採用方式: 抽出完全（1144 字）+ 全ヒット検索可（「怪物企業の実力」「重要な意味がある」「サプライチェーン」等）。

## 結果（影響）

### ユーザー影響（破壊的変更）

従来、VERTICAL 本を `--turn-direction prev`（左矢印相当）で読み進めていた場合:
- **修正後は逆送りになる**。
- 正しい使用法: `--turn-direction next`（修正後はこれが左矢印を自動選択）。

### コンテンツ

- `--mode vertical` 指定時に macOS Sonoma 以降が必須になる（LiveText requirement）。
  旧版 0.2.2 以前は縦書き OCR 非対応（Vision のみ、結果 0 件）。
  0.2.3 以降で再生成すると正しく認識・検索可能化。
- PDF のテキスト層：縦書きで右列→左列の読み順で正しく配置・検索可能。

### 実装影響

- `window_controller.key_code_for()` / `window_controller.turn_page()`: mode パラメータ追加。
- `ocr/apple_vision._recognize_raw()` / `.recognize()`: mode パラメータ追加。
  VERTICAL で ocrmac ImportError が発生した場合（pre-Sonoma）は例外伝播（silent fallback で空 PDF になることを避ける）。
- `pdf_writer.insert_spec_for()`: mode パラメータ追加。VERTICAL 列判定と rotate=270 配置。
- `orchestrator.run()` / `cli.run()`: mode を各モジュールへ伝播。

テスト観点：
- キーコード対応（mode 別）、LiveText/Vision の選択、列判定と rotate=270 配置、
  縦書きテキストの読み順ソート（右列→左列→列内上→下）、
  実 PDF ビューアでの縦書き検索・選択可能性。
