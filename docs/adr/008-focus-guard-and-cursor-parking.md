# ADR-008: フォーカス喪失検知＋カーソル退避で誤送り防止

- ステータス: 採用済み
- 日付: 2026-07-07
- 影響: NFR-01 堅牢性要件の「Kindle 前面喪失」部分を実装。ダイアログ検知は将来拡張

## 背景

Kindle 前面喪失時、macOS System Events は key code を最前面のアプリに送出するため、
Kindle へのページ送りが空振りになる。結果、orchestrator が「ページが変わらない＝巻末」と誤認し、
`stop_after` の既定値 2 で即座に実行を終了する。

実機プローブ（`scripts/probe_focus_overlay.py`）で実証:
- Finder が前面の時、矢印キー送出は Finder に到達し Kindle のページが送られない
- `activate()` でページ送達が確実に回復
- 同時にカーソルを読書領域外に退避させるとシークバー/ツールバー等のオーバーレイが
  表示されず、あるいは速やかに消える（オートハイド）

前面判定の性能:
- `System Events... whose frontmost is true` (osascript): 実測 約 500-600ms
- `NSWorkspace.sharedWorkspace().frontmostApplication()` (AppKit in-process): 実測 約 0.01ms
  約 **50000～60000 倍高速**のため、毎フレーム判定可能

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| **AppKit NSWorkspace（採用）** | in-process で高速（約 0.01ms）。既存 pyobjc 推移的依存を昇格するだけ | AppKit 直接依存。テスト時は monkeypatch が必須 |
| System Events osascript | subprocess で側面的。テスト用 stub の差し替えが容易 | 遅い（約 500-600ms/回）。毎フレーム判定不可能 |
| 何もしない（運用で対応） | 実装コスト 0。user がタブを離れないよう注意すれば回避可 | **このコストは user に転嫁される**。実務的でない |

## 決定

### (1) フォーカス判定: AppKit NSWorkspace

`WindowController.is_frontmost() -> bool` メソッドを追加:
```python
def is_frontmost(self) -> bool:
    return frontmost_app_name() == self.process_name  # "Kindle"
```

glue 関数 `frontmost_app_name()` は `NSWorkspace.sharedWorkspace().frontmostApplication()` に
直結し、テスト時は monkeypatch 可能に分離。

### (2) 前面復帰: 段階的リカバリ

`WindowController.ensure_frontmost() -> bool` メソッド:
- 判定→activate→0.5s 待機→再判定を最大 3 試行
- 成功時に `True` 返却。失敗時に `False`

Orchestrator の `_recover_focus(config)` が呼び出し:
- `ensure_frontmost()` 成功 → 警告なし、自動回復（ユーザー無視の瞬間的フォーカス奪取対応）
- `ensure_frontmost()` 失敗 → 1 回の警告「Kindle が最前面でない、自動再開を待つ」
  その後、**受動ポーリング** (is_frontmost チェック 2 秒間隔、activate 呼ばない)
  で user が意図的に他アプリを使っている時に focus を奪わない
- 受動ポーリング中に復帰検出 → activate + park_cursor して再開
- `config.focus_timeout_seconds` 回数超過 → RuntimeError で停止（checkpoint 保持、再実行で追記再開）

### (3) カーソル退避: Quartz CGEventPost

`WindowController.park_cursor(region)` メソッド:
- `get_window_frame()` で Kindle ウィンドウの矩形を取得（失敗時は calibration region へ fallback）
- `derive_park_point(region, window_frame)` で右上外側の点を導出: `(x + w + 60, y - 60)`
- `post_mouse_move(x, y)` で Quartz `CGEventPost(kCGHIDEventTap, mouse-moved イベント)` を合成
  - AppleScript カーソル制御（`System Events set mouse location`）は実際に pointer を動かさない（未検証：検証環境では効果が再現されず）
  - Quartz CGEventPost は実イベント合成だが、オーバーレイ消滅効果は検証環境では再現されず。オートハイド（静止 4 秒で消滅）が主な消滅メカニズム

### (4) Escape 送出は却下

フルスクリーン解除リスク & ページ送り失敗のヘッジとしては弱い（Escape が効かない状況もあり）。
カーソル退避（オーバーレイ消滅）+ 主動的な前面復帰で十分。

## 実装の詳細

### WindowController の新メソッド・純粋関数

```python
def is_frontmost(self) -> bool
def ensure_frontmost(self) -> bool
def get_window_frame(self) -> tuple[int, int, int, int] | None
def park_cursor(self, region: ScreenRegion) -> None

def frontmost_app_name() -> str | None  # glue
def post_mouse_move(x: float, y: float) -> None  # glue
def parse_window_frame(position_raw: str, size_raw: str) -> tuple[int, int, int, int] | None  # pure
def derive_park_point(region: ScreenRegion, window_frame: ...) -> tuple[float, float]  # pure
```

### Orchestrator の変更

- `run()` 開始時に `park_cursor()` 1 回（オーバーレイ初期化）
- **各キャプチャ確定直後**にフォーカスゲート: `is_frontmost()` が False なら
  そのフレームを破棄（比較・SHA・turn に到達させない）し `_recover_focus(config)` へ
  - streak 汚染・キー漏れを構造的に防止
- 同一ページ判定時（`same_streak == 1`）の one-shot recovery：
  activate + park_cursor（キー送出は効いたが display 反映待ちの残余ケース対応）

### RunConfig の新フィールド

```python
focus_timeout_seconds: float = 60.0  # --focus-timeout CLI オプション対応
```

CLI validation: `--focus-timeout` は `min=0` (open)、つまり 0 より大きい値のみ受け入れ

## 理由

- **性能**: in-process NSWorkspace (約 0.01ms) → System Events (約 500-600ms) との圧倒的差で、
  毎フレーム判定可能（ポーリング間隔 2s に比べて十分余裕）

- **信頼性**: activate() 試行 3 回で「瞬間的 focus 奪取」はカバー。
  受動ポーリング (activate 呼ばない) で user の意思を尊重

- **テスト容易性**: 純粋関数とテスト時 monkeypatch 可能な glue で分離

- **非侵襲**: Escape 却下で「unintended fullscreen exit」リスク排除

## 結果（影響）

### API 追加

- `WindowController.is_frontmost()`, `ensure_frontmost()`, `get_window_frame()`, `park_cursor(region)`
- glue: `frontmost_app_name()`, `post_mouse_move(x, y)`
- pure: `parse_window_frame()`, `derive_park_point()`
- `Orchestrator._recover_focus(config)`

### 依存

- `pyobjc-framework-cocoa>=12.2.1` を dependencies に昇格（AppKit.NSWorkspace 使用）
  （Quartz は既に ADR-007 で推移的依存のため、lock ファイル更新なし）

### 外部境界

- `window_controller.py` が AppKit に直接依存（in-process）
- System Events osascript 使用は `get_window_frame()` に限定（位置取得のため、前面判定には非使用）

### Orchestrator の意味論（不変）

- `stop_after` の終端判定は不変（連続 N 回の同一）
- `max_pages` 安全弁も不変（累積ページ数）
- フォーカス復帰に失敗した場合は RuntimeError で停止するが、checkpoint は保持されるため
  user が Kindle を前面に戻して再実行すると追記再開

## 例外

- pre-Sonoma での `--mode vertical` 非サポートと独立（別途 ocrmac ImportError）
- ダイアログ検知は実装されない（将来の NFR-01 拡張）

## 参考資料

- `scripts/probe_focus_overlay.py` — 実機プローブ・測定値記録
- `docs/design/pipeline-and-states.md` §6 — 異常系フロー
- `docs/operations/setup-and-usage.md` §5 — 運用注意書き
