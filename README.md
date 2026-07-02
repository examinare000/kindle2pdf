# kindle2pdf

agentDevTemplate を基盤に作成した開発プロジェクト。
エージェント指示書（`agent-rules/` / `CLAUDE.md` / `AGENT.md` / `GEMINI.md` /
`.claude/agents` / `.claude/hooks` / 共通 `scripts/`）は agentDevTemplate 実体への
**symlink** で参照している（正本はテンプレ側。テンプレ更新が自動で反映される）。

## 指示書の修復

clone 直後や symlink 切れ時は、agentDevTemplate を配置した上で再生成/修復する:

```bash
# agent-rules 単体の修復（絶対パス指定推奨）
AGENT_RULES_SRC="<agentDevTemplate>/agent-rules" bash scripts/setup-agent-rules.sh
```

## ルール

優先度・一覧は `agent-rules/README.md` を参照。矛盾時は番号が大きいファイルを優先。
