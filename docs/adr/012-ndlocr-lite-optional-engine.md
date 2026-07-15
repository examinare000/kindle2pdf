# ADR-012: NDLOCR-Lite をオプション OCR エンジンとして追加

- ステータス: 採用済み
- 日付: 2026-07-15
- 影響: `--ocr apple|ndl` で OCR エンジンを選択可能（既定: apple）、NDLOCR-Lite インストール手順追加
  （その後 ADR-010「Windows対応」により `--ocr` に `windows` が追加され、`ndl` は macOS/Windows 両対応の
  プラットフォーム中立エンジンとして `platform_factory.create_ocr_engine()` に統合された。詳細は本文末尾を参照）

## 背景

ADR-001 で Apple Vision を既定 OCR エンジンとして採用しており、オフライン・無料・macOS ネイティブという要件を満たしている。
一方、実装当時（2026-02 より前）の NDLOCR（`ndlocr_cli`）は GPU 前提で、手元の環境（macOS Apple Silicon）での導入が困難であった。

2026-02 に NDLOCR-Lite が公開され、以下の特性により導入障壁が解消された：
- **ONNX/CPU 動作**: GPU 不要
- **軽量**: macOS Apple Silicon で動作確認済み
- **CC BY 4.0**: 許可ライセンス
- **行検出の信頼度・読み順整序**: OCR 品質向上の可能性

既定を Apple Vision のまま変更しない理由：
- 現時点での実測比較がまだ未実施
- 既存ユーザーの動作継続性を保つ
- 将来、広域な利用者から実測フィードバックを得たうえで既定変更を判断

本決定では、NDLOCR-Lite をオプション選択可能にし、評価環境・高精度志向のユーザーが試用できる構造とする。

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| **NDLOCR-Lite をオプション追加（採用）** | Apple Vision 既定は保持。隔離環境で評価・比較可能。実測データを集めたうえで既定切り替え判断が可能 | 環境の複雑度増加（別 `uv tool` 環境）。Pillow バージョン衝突対策が必要 |
| NDLOCR-Lite を既定に切り替え | 高精度・日本語最適化を前面に | 実測比較なしの決定。ユーザー影響（Apple Vision から切り替え時の動作差異） |
| 旧 NDLOCR（`ndlocr_cli`）を採用 | 従来通り | GPU 前提のため手元環境で動作困難。導入障壁が高い（本リリース対象外） |

## 決定

### (1) OCR エンジン選択オプションの追加

**CLI インターフェース**:
```bash
uv run kindle2pdf run --mode vertical --title "書名" --ocr apple   # 既定、Apple Vision
uv run kindle2pdf run --mode vertical --title "書名" --ocr ndl     # NDLOCR-Lite を使用
```

- `--ocr` パラメータは `run` コマンドに追加
- 既定値: `apple`（変更なし）
- 選択肢: `apple` / `ndl`

### (2) NDLOCR-Lite の隔離環境への導入

NDLOCR-Lite が `pillow==12.1.1` を固定（内部依存）するのに対し、本体は `pillow>=12.3.0` を要求しているため、
環境を分離して導入する（本体環境に入れると衝突）。

**導入方法**:
```bash
uv tool install git+https://github.com/ndl-lab/ndlocr-lite
```

これにより `~/.local/bin/ndlocr-lite`（またはツール環境内の PATH）に CLI が配置される。
本体が subprocess で呼び出す時点で検出されなければ、キャプチャ開始前にエラーメッセージと導入手順を表示して即失敗。

### (3) 実装上の特性

**ファイル**:
- `src/kindle2pdf/ocr/ndl.py`: `NdlOcrEngine` クラス
- `src/kindle2pdf/ocr/base.py`: `OcrEngine` 抽象ベース（既存、インターフェース不変）
- `scripts/compare_ocr.py`: 両エンジンの認識結果・処理時間を並記する比較スクリプト

**動作方式**:
- `NdlOcrEngine` は外部 CLI `ndlocr-lite` を subprocess で起動
- JSON 出力をパースして `OcrResult` にマップ
- **モード対応**: 
  - `PageMode.VERTICAL`（縦書き）: `--enable-tcy` フラグを付与（行方向の最適化）
  - `PageMode.HORIZONTAL`（横書き）: フラグなし

**処理時間特性**:
- 1 ページあたり数秒のオーバーヘッド（subprocess 起動時にモデル同梱 ONNX ファイル4ファイルの合計約157MB をロード）
- 評価・比較目的では許容

**信頼度**: `confidence` は行検出の信頼度を 0.0–1.0 で報告（Apple Vision の normalized_bbox と同じ値域）

**読み順**: 出力は行単位で xy-cut により読み順整序済み

### (4) Resume 時のエンジン混在について

1 つの PDF 内で複数エンジンの認識結果が混在すると品質が不均一になるため、非推奨。
コードでは機械的には防いでいないが、運用上の注意として ドキュメントに記載。

### (5) 依存・互換性

- NDLOCR-Lite: git リポジトリ源泉 install（PyPI なし）
- Pillow: 本体と隔離環境で独立管理（uv tool による隔離が前提）
- 他の OCR エンジン追加時: `OcrEngine` 抽象を実装するだけで対応可能（既存の拡張ポイント）

## 理由

### NDLOCR-Lite の導入障壁が解消

- 旧 NDLOCR（`ndlocr_cli`）は GPU 必須のため手元環境で不可
- NDLOCR-Lite (2026-02 公開) で CPU/ONNX 動作が可能に → 導入候補化

### 既定は変更しない（段階的な評価）

- 実測比較データがまだ蓄積されていない
- Apple Vision も十分な性能を持つ（私的複製用途では合理的な選択）
- 既定変更は、利用者フィードバック・実測比較を経たうえで別途決定
- 今回は「選択肢を提供」に留める

### Pillow 衝突への対処

- NDLOCR-Lite が `pillow==12.1.1` 固定で本体 `>=12.3.0` と衝突
- `uv tool` による隔離は、同一マシン上で複数プロジェクト環境を持つ Rust-Tool 生態に合わせた標準的な解法
- 本体環境の污染を防ぎ、ユーザーの既存セットアップを保護

### 比較スクリプトによる検証

`scripts/compare_ocr.py` により、同じページ画像セットで両エンジンの認識結果・処理時間を並記比較でき、
実装後の評価効率が向上。

## 結果（影響）

### API・インターフェース

- `OcrEngine` ベース抽象は不変（拡張ポイント）
- `Orchestrator` / `RunConfig` は不変（`--ocr` パラメータ追加のみ）

### 外部境界の変化

- **新オプション**: `--ocr apple|ndl`（既定: `apple`）
- **新ファイル**: `src/kindle2pdf/ocr/ndl.py`
- **新スクリプト**: `scripts/compare_ocr.py`（両エンジン比較ツール）
- **新セットアップステップ**: `uv tool install git+https://github.com/ndl-lab/ndlocr-lite`（NDLOCR-Lite 使用時のみ）

### ユーザー影響

**Apple Vision 既定のユーザー（大多数）**:
- 動作変化なし。`--ocr` パラメータは省略時に `apple` が使われる。

**NDLOCR-Lite を試用したいユーザー**:
- `uv tool install git+https://github.com/ndl-lab/ndlocr-lite` で NDLOCR-Lite 導入
- `--ocr ndl` で選択
- 処理時間増加（1ページ数秒のオーバーヘッド）を許容できる評価・比較目的で活用
- 問題報告・実測比較データは将来の既定切り替え判断の参考に

**既定エンジン切り替え時（別途決定、将来）**:
- 実測比較・ユーザーフィードバック・品質評価を踏まえて判断
- 切り替え時は新バージョンでの変更ログに明記

### ドキュメント影響

- `README.md`: OCR エンジン選択方法・NDLOCR-Lite 導入手順・比較スクリプト使い方を追記
- `docs/operations/setup-and-usage.md`: `--ocr` オプション説明、resume 時の注意を追加
- `docs/adr/001-ocr-engine.md`: 参照時に「001 の将来拡張として 010 で実現」とコメント可能

### 既知の制限

**行粒度 bbox と透明テキストハイライト位置の乖離（横書き）**:
NDLOCR-Lite は横書きでも行単位で bounding box を返す（Apple Vision の単語粒度より粗い）。
長い行では PDF ビューアの「透明テキスト検索」時にハイライト位置が実際の行 bbox より狭くなり得る既知の品質特性。
評価・テスト時は同じページ画像で両エンジンの結果を並べて確認することで、どの程度の乖離が生じるか把握できる（`scripts/compare_ocr.py` 参照）。

## 見送った代替案

### (A) NDLOCR-Lite を既定に

実測比較・ユーザーフィードバック無しの判定のため、見送り。
現段階では「選択肢提供」に限定し、データを集めてから判断するのが慎重。
パフォーマンス（1 ページ数秒のオーバーヘッド）も Apple Vision より劣るため、デスク市場での既定化は推奨されない。

### (B) Pillow を同一環境にインストール

- Pillow 衝突のため不可（環境汚染、既存ユーザー影響）
- `uv tool` による隔離が標準的な解法

## 参考資料

- `src/kindle2pdf/ocr/base.py` — `OcrEngine` 抽象インターフェース
- `src/kindle2pdf/ocr/apple_vision.py` — Apple Vision 実装（参考）
- `src/kindle2pdf/ocr/ndl.py` — NDLOCR-Lite 実装
- `scripts/compare_ocr.py` — 両エンジン比較スクリプト
- NDLOCR-Lite リポジトリ: https://github.com/ndl-lab/ndlocr-lite
- ADR-001 — OCR エンジン初期選定
- ADR-010 — Windows (Kindle for PC) 対応のプラットフォーム分離アーキテクチャ

## 追記（Windows対応統合、2026-07-15）

ADR-010 の Windows 対応により OCR エンジン生成は `platform_factory.create_ocr_engine(name, mode, quality)`
に一本化された。`ndl` は元々 macOS 専用ではなく外部 CLI 呼び出しであるため、`apple`/`windows` と異なり
`sys.platform` 分岐を持たず、macOS/Windows いずれでも `--ocr ndl` として選択可能。実装は
`platform_factory.py` 内の `ndlocr-lite` 実行ファイル存在チェック（`shutil.which`）に統合され、
`cli.py` 側の `--ocr` 選択肢は `apple|windows|ndl` の3種、既定値は OS 自動選択（`_default_ocr_choice()`）となった。
