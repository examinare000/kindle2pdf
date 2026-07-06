# kindle2pdf

Kindle for Mac で開いた書籍を自動でページ送り・画面キャプチャし、Apple Vision で
OCR して**検索可能 PDF（原本画像 + 不可視テキスト層）**として保存する私的アーカイブ CLI。

> 対象は**自分が正規購入・所有する書籍の私的複製**のみ。生成物の配布・共有は行わない。
> macOS 専用（画面収録・アクセシビリティの TCC 権限が必要）。DRM 解除は行わない。

## クイックスタート

```bash
# 依存導入（Python 3.12+ / uv）
uv sync

# 1. Kindle の本文領域をキャリブレーション（Cmd+Shift+4 で座標を確認）
uv run kindle2pdf calibrate --rect "x,y,width,height"

# 2. 自動キャプチャ → OCR → PDF 生成（縦書きの例）
uv run kindle2pdf run --mode vertical --title "書名"
```

出力は `./output/<書名>.pdf`。中断しても同じ `--output-dir`・同じ書名で再実行すれば
チェックポイントから追記再開される。クリック送り（`--turn click`）を使う場合は
`brew install cliclick` が必要。

詳細な手順・権限設定・トラブルシューティングは
[`docs/operations/setup-and-usage.md`](docs/operations/setup-and-usage.md)、
ドキュメント全体の索引は [`docs/README.md`](docs/README.md) を参照。

## 開発

```bash
uv run pytest   # テスト
```

設計・要件は `docs/`（PRD / 設計 / ADR / データ契約）に集約している。

### エージェント指示書について

本リポジトリは agentDevTemplate を基盤にしており、エージェント指示書
（`agent-rules/` / `CLAUDE.md` / `AGENT.md` / `GEMINI.md` / `.claude/agents` /
`.claude/hooks` / 共通 `scripts/`）は agentDevTemplate 実体への **symlink** で参照している
（正本はテンプレ側。テンプレ更新が自動で反映される）。

clone 直後や symlink 切れ時は、agentDevTemplate を配置した上で再生成/修復する:

```bash
# agent-rules 単体の修復（絶対パス指定推奨）
AGENT_RULES_SRC="<agentDevTemplate>/agent-rules" bash scripts/setup-agent-rules.sh
```

ルールの優先度・一覧は `agent-rules/README.md` を参照。矛盾時は番号が大きいファイルを優先。
