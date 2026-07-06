# ADR-007: キャプチャ方式を screencapture subprocess から Quartz ネイティブへ

- ステータス: 採用済み
- 日付: 2026-07-06
- 影響: ADR-005 のキャプチャ方式部分を置換（ページ送り方式・キー/クリック送出は ADR-005 のまま有効）

## 背景

ADR-005 では Kindle for Mac の画面キャプチャを `screencapture` サブプロセスで実現していた。
実測で、1 回のキャプチャに約 100ms の時間がかかり、ページめくり後の安定待ちポーリングの
律速段階であった。一方、画像バッファの読込・一時ファイルの書込/読込を OS が処理する
オーバーヘッドが支配的。

## 検討した選択肢

| 選択肢 | メリット | デメリット |
|--------|----------|-----------|
| `screencapture` subprocess（現状） | subprocess 管理が単純。権限未許可の失敗は process 非ゼロ終了で明示 | ～100ms/回。一時ファイル I/O オーバーヘッド。エスカレーション検討余地 |
| Quartz in-process（採用） | ネイティブ直接呼び出し。一時ファイル不要。実測 ～21ms/回（約 5 倍高速） | Retina/多ディスプレイで座標系を自分で管理。権限未許可時は CGImage=None のサイレント返却 |
| ScreenCaptureKit（SCScreenshotManager） | 公式新 API（iOS 17+/macOS 14.1+）。サスティナビリティ | 内部実装未確定。現在のテストカバレッジが効かない可能性。Quartz 廃止後の代替としては有効 |

## 決定

**Quartz `CGDisplayCreateImageForRect` によるネイティブ in-process キャプチャを採用。**

pyobjc（`pyobjc-framework-quartz`）を直接依存として昇格し、subprocess 境界を廃止する。

### 実装上の分離戦略

キャプチャロジックを以下の層に分離し、テスト可能性と境界管理を維持:

1. **純粋関数** 2 つ（テスト実装で置き換え可）:
   - `resolve_display(region: ScreenRegion, displays) -> (displayID, local_rect)`：
     グローバル座標の region を対象ディスプレイとそのローカル矩形に変換。
     displays に含まれない region は ValueError で再キャリブレーション案内。
   - `bgra_bytes_to_rgb_image(raw_bytes, width, height, bytes_per_row) -> Image`：
     BGRA（32bpp、little-endian）ピクセル列を PIL RGB に変換。行パディング対応。

2. **glue 関数** 3 つ（テスト時の monkeypatch 対象）:
   - `list_displays() -> [(displayID, (x, y, w, h))]`：Quartz API `CGGetActiveDisplayList` + `CGDisplayBounds` のラッパー。
   - `capture_display_rect(displayID, local_rect) -> (raw_bytes, width, height, bytes_per_row)`：
     `CGDisplayCreateImageForRect` のラッパー。bitmap 形式を検証（32bpp、little-endian alpha-first）し、
     想定外なら RuntimeError。CGImage=None（ビットマップレイアウト不対応）も RuntimeError。
   - `check_screen_capture_access() -> bool`：`CGPreflightScreenCaptureAccess` で権限確認。

3. **ScreenCapturer クラス** （権限キャッシュ）:
   - `capture(region: ScreenRegion) -> Image`：
     初回実行時に権限をキャッシュ確認し、未許可なら Screen Recording 権限案内付き RuntimeError で停止。
     以降の呼び出しはキャッシュ値を使用。権限を後付与・再付与した場合は再実行時に再確認。

## 理由

- **性能**: サブプロセス生成・PNG 書込/読込のオーバーヘッド排除で実測 100ms → 21ms（約 5 倍、開発機 macOS/Retina 環境での単発実測の参考値。リポジトリに恒久ベンチマークは含めない）。
  ページめくり後の安定待ちポーリングが高速化され、全体の処理時間が短縮。

- **簡潔性**: 一時ファイル管理を廃止。メモリ上で完結。

- **信頼性**: 権限未許可の検出を明示化。screencapture では「壁紙のみ画像を返す」という
  サイレント失敗があるが、プリフライトで事前確認し RuntimeError で明示エラー化。

- **テスト容易性**: 純粋関数 2 つは値ベースで単体テスト。glue 3 つは monkeypatch で Fake/stub に置き換え可能。

## 結果（影響）

### 座標系・Retina 扱い（不変）

`ScreenCapturer.capture(region: ScreenRegion) -> Image` の契約は変わらない:
- region は pt（グローバル座標）。
- 返す Image は px。Retina では `px = pt × backing_scale`。
- 返された Image の `.size` が OCR・px→pt 変換の基準。

### 依存

- `pyobjc-framework-quartz>=12.2.1` を `pyproject.toml` dependencies に昇格（ocrmac 経由で既に推移的依存だった）。
- `subprocess` / `screencapture` の直接依存を廃止。

### 外部境界の変化

- `screen_capturer.py` が OS の Quartz API に直接依存（subprocess ではなく）。
  ただしテスト時は glue 3 関数を monkeypatch すれば Fake を注入可能。
- 権限エラー時の失敗モード：subprocess 非ゼロ終了から「事前確認→RuntimeError」へ。
  ユーザーには同じく Screen Recording 権限案内を出力。

### CGDisplayCreateImageForRect の廃止リスク

Quartz API の廃止リスクがあるが、以下の理由で受容可能:

1. **Apple の推奨後継**: ScreenCaptureKit（SCScreenshotManager）。macOS 14.1+。
2. **影響範囲の局所化**: capture_display_rect 1 関数の実装を置き換えるのみで、契約は不変。
3. **時間的猶予**: Quartz は数年のうちに廃止される見込み（推定 3〜5 年）。
4. **対応計画**: ScreenCaptureKit への移行 ADR を別途起案すれば、既存テストと契約は流用可能。

## 例外

なし。
