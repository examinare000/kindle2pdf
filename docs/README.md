# kindle2pdf ドキュメント索引

- 対象読者: 本プロジェクトの開発者・AI エージェント
- 最終更新日: 2026-07-02

Kindle for Mac を自動キャプチャ・OCR し、検索可能 PDF（原本画像 + 不可視テキスト層）へ
蒸留する私的アーカイブ CLI アプリのドキュメント群。**Markdown を単一正本**とし、
図は Mermaid、設計書に実装コードは掲載しない（実装の正本はコード）。

## 推奨読順

1. 要件を掴む → `prd/kindle2pdf-prd.md`
2. 全体像を掴む → `design/architecture.md`
3. 決定の理由を知る → `adr/`（連番）
4. 実装契約を確認 → `design/modules.md`, `tech/data-contracts.md`
5. 動かす → `operations/setup-and-usage.md`

## ドキュメント一覧

| 区分 | パス | 内容 |
|------|------|------|
| PRD | `prd/kindle2pdf-prd.md` | 目的・機能/非機能要件・受け入れ基準 |
| 設計（全体） | `design/architecture.md` | アーキテクチャ・モジュール分割・依存方向・パイプライン |
| 設計（モジュール） | `design/modules.md` | 各モジュールの責務・IF契約・エラー処理 |
| 設計（フロー/状態） | `design/pipeline-and-states.md` | 処理シーケンス・終端判定・状態遷移・中断復帰 |
| 技術 | `tech/data-contracts.md` | データモデル・座標系規約・設定/チェックポイントのスキーマ |
| ADR | `adr/001`〜`adr/005` | OCR/実行モデル/PDF形式/実装言語/キャプチャ方式の決定 |
| 運用 | `operations/setup-and-usage.md` | 権限・セットアップ・利用手順・トラブルシューティング |

## 関連（作業領域）

| パス | 内容 |
|------|------|
| `superpowers/plans/2026-07-02-kindle2pdf.md` | TDD ベースの実装計画（14 タスク・方針レベル） |

> 設計の正本は `design/` に一本化した。旧 `superpowers/specs/`（ブレインストーミング段階の
> 基本設計）は本詳細設計へ統合し退役済み（経緯は git 履歴を参照）。
> 用語・データ契約の正本は `tech/data-contracts.md`。各設計書はここで定義した型名・座標系規約を参照する。
