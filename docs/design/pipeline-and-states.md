# 詳細設計: パイプライン・状態遷移・終端判定

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-12
- 関連: `architecture.md` / `modules.md` / `../tech/data-contracts.md`

## 1. 処理シーケンス（1 冊の run）

```mermaid
sequenceDiagram
    participant CLI
    participant O as Orchestrator
    participant W as WindowController
    participant C as ScreenCapturer
    participant D as PageDetector
    participant R as OcrEngine
    participant I as ImageOptimizer
    participant P as PdfWriter
    participant K as Checkpoint

    CLI->>W: activate()（Kindle 前面化）
    CLI->>O: run(config)
    O->>P: page_count() / K.pages_done() を突合（再開時の整合性検証）
    O->>W: park_cursor(region)（初期化：オーバーレイ防止）
    loop pages_done_at_start + local < max_pages
        O->>C: capture(region)
        C-->>O: image（px。Retina では pt×backing_scale）
        O->>W: is_frontmost()（フォーカスゲート）
        alt Kindle が前面でない
            note over O: フレームを破棄
            O->>O: _recover_focus() へ
        else Kindle が前面
            alt 直前と同一（変化なし）
                O->>O: 連続一致カウント++
                note over O: 連続 stop_after 回で終端 → break
                alt same_streak == 1 時
                    O->>W: activate()（one-shot recovery）
                    O->>W: park_cursor(region)
                end
                O->>W: turn_page(...)（送りのみ・追記しない）
            else 新規ページ
            note over O: SHA 計算 → in_flight マーク
            O->>K: mark_in_flight(sha)
            O->>W: turn_page(method, direction, mode, click_point)
            note over W: ページめくりアニメ実行中<br/>以下の処理と並列実行
            O->>R: recognize(image, mode)
            R-->>O: OcrResult（読み順ソート済み・bbox は px）
            O->>I: to_bytes(image, optimize)
            note over I: 無効=ロスレスPNG / 有効=縮小・モノクロ・JPEG
            I-->>O: (bytes, format)
            O->>P: add_page(bytes, page_pt=領域pt, result, ocr_px=image実寸)
            note over P: px→pt 倍率でテキスト層配置・増分保存
            O->>K: record(pages, output_pdf, last_page_sha)
            note over K: in_flight マーク消去
        end
    end
    end
    alt 追記ページ数 == 0
        O-->>CLI: エラー終了（空 PDF を生成しない）
    else
        O->>P: finalize(title, author)
        P-->>CLI: 検索可能 PDF
    end
```

## 2. ページ処理の状態遷移

```mermaid
stateDiagram-v2
    [*] --> Capture
    Capture --> Compare: 画像取得
    Compare --> TerminalCheck: 直前と同一
    Compare --> Process: 差分あり（新規）
    TerminalCheck --> Turn: 連続一致 < 閾値
    TerminalCheck --> Finalize: 連続一致 >= 閾値（終端確定）
    Process --> Turn: OCR→最適化→PDF追記→記録
    Turn --> Capture: 送り後 安定待ち
    Turn --> Finalize: pages >= max_pages（安全弁）
    Finalize --> [*]
```

## 3. 終端検出アルゴリズム

- ページ送り後にキャプチャし、**直前ページと同一**なら「送っても変化なし」とみなす。
- 同一が **連続 `stop_after` 回**続いたら巻末確定。**既定は 2**（誤終端＝本の途中打ち切りの
  コストは高く、逆に数ページ余分に送るコストは低いため、非対称に fail-safe 側へ倒す）。
- 併せて **`max_pages` 安全弁**：終端が検出されなくても上限で必ず停止（暴走・無限ループ防止）。
  判定は累積ページ（`pages_done_at_start + local`）で行う。
- 「同一判定」は `PageDetector.is_same_page`（タイル最大差分比率 < `diff_threshold`）を用いる。
  差分メトリクスはページ全体を 16×16 グリッド化し、各タイルの平均差分の最大値を用いることで、
  余白の大きいページでの本文変化の希釈を排除（ADR-009 参照）。
  `stop_after`・`diff_threshold` は `RunConfig`/CLI（`--stop-after` / `--diff-threshold`）で調整可能。
- 白紙・章扉・見開き演出など「連続してほぼ同一」になりうる箇所で誤終端しないよう、既定を堅くする。

## 4. 安定待ち（アニメーション完了検出）

- 送り直後はページめくりアニメでフレームがブレる。一定間隔でポーリングし、連続フレームの
  差分が `diff_threshold` 以下に収束するまで待ってからキャプチャ対象を確定する（`PageDetector.is_stable`）。
- パラメータ（内部定数・調整可）: ポーリング間隔、最小サンプル数、収束に要する連続一致数（≥2）、タイムアウト。
- **中間フレーム誤検出の対策**: 安定確定後にもう 1 回追加キャプチャして再検証する二段階チェックを行う
  （ページめくり途中の混在描画を「安定」と誤認しないため）。
- タイムアウト時は最後のフレームを採用しつつ警告する（ローディング未完了の可能性を運用で認識）。

## 5. 中断復帰（先行ページ送り対応）

### 基本的な復帰メカニズム

- 各ページ追記後に PDF を増分保存し、`Checkpoint.record(pages, output_pdf, last_page_sha)` を書く。
  **同時に in_flight マーカを消去**する。
- 再実行時は起動時に **`Checkpoint.pages_done()` と 既存 PDF の `PdfWriter.page_count()` を突合**し、
  不一致なら警告して安全側に調停する（データロス・重複を検出できるようにする）。

### in_flight マーカーによるクラッシュ検出

**先行ページ送り**（§1 シーケンス図）により、SHA 計算 → `mark_in_flight(sha)` → `turn_page()` 
の直後にクラッシュする窓が生まれる：

- ✓ turn_page() 発行されたが OCR/record() 完了せず → ページ欠落の恐れ
- ← 同時に `in_flight_sha` で中断ポイントを記録、起動時に警告

**起動時の動作**：
- `checkpoint.in_flight_sha()` が非 None なら UserWarning：
  「前回実行が turn_page() 後に中断。1 ページ欠落の恐れ。Kindle を 1 ページ戻して再実行してください」
- 続行（abort しない）：以下の復帰ロジックで自動復帰が安全

### クラッシュパターン別の復帰

#### パターン A: turn_page 前クラッシュ
mark_in_flight(N) 直後、turn_page(N) 前に中断した場合。

- **画面状態**: N のまま（turn が実行されていない）
- **チェックポイント**: in_flight 残存、last_page_sha = N-1
- **再開後**: キャプチャ = N（SHA = last_page_sha = N-1 と一致）
- **prev_sha スキップ分岐で処理**: SHA が last_page_sha と一致 → 破棄（追記しない）+ turn_page()
  - この分岐は追記しないため、continue で新しいループへ
- **結果**: N は turn_page() で送られ、N+1 が新規ページ分岐で追記される（二重追記なし）

#### パターン B: turn_page 後・record 前クラッシュ
turn_page(N) 実行後、OCR/add_page/record 前に中断した場合。

- **画面状態**: N+1 に進んでいる（turn が実行済み）
- **チェックポイント**: in_flight 残存（N の SHA）、last_page_sha = N-1
- **再開時警告**: in_flight_sha が記録されているため、起動時に警告が表示される
- **ユーザーが 1 ページ戻した場合**: 画面に N が表示される
- **再開後**: キャプチャ = N（SHA = 最新フレーム、last_page_sha = N-1 と不一致）
- **prev_sha スキップ分岐は発火しない**: SHA が一致しないため条件不満足
- **新規ページ分岐で処理**: mark_in_flight(N) → turn_page() → OCR → add_page → record(N)
  - N が PDF に追記される（欠落復帰）
- **責務**: (1) 戻した先のコミット済みページの二重追記防止（パターン A）(2) 手動リカバリで戻しすぎた場合の安全弁 (3) turn が Kindle に届かないまま中断した場合の防御

**重要**: prev_sha スキップ分岐は「破棄+turn」分岐であり、パターン B での追記を担わない。
パターン B の欠落復帰は新規ページ分岐で行われる。

### 大規模ズレ対応（自動化不可）

大きな表示位置ズレ（アプリ再起動で先頭に戻る等）は、ハッシュ一致/不一致だけでは「正常な 1 ページ
前進」と区別できないため自動判定しない。運用手順（再開前に手動でページを合わせ 1 ページ試し送りで
確認）で担保する。

### その他

- 追記再開ではストリーミングのため既生成ページの再 OCR は行わない。
- 完了時（`finalize` 成功後）はチェックポイントを `clear()` する（同一出力先・同一書名の
  次回実行が前回の `pages_done` / `last_page_sha` / `in_flight_sha` を引き継がないようにする）。

## 6. 異常系・堅牢性

**Kindle 前面喪失検知は実装済み** (ADR-008)。毎フレーム前面判定、フォーカス喪失時は
フレーム破棄 → 警告 → 自動復帰（最大 3 試行）→ 受動ポーリング（activate 呼ばない）
→ 復帰検出で自動再開 → タイムアウトで中止。想定外ダイアログ検知は将来拡張。

```mermaid
flowchart TD
    A[ループ中] --> B{Kindle 前面?}
    B -- いいえ --> P[フレーム破棄・一時停止・警告]
    B -- はい --> C{想定外ダイアログ?}
    C -- はい --> P
    C -- いいえ --> D[通常処理継続]
    P --> E{復帰<br/>timeoutまで?}
    E -- はい --> D
    E -- いいえ --> F[RuntimeError・チェックポイント保持]
```

| 事象 | 対応 |
|------|------|
| Kindle 前面喪失 | フレーム破棄→一時停止・警告→自動復帰（最大 3 試行）→受動ポーリング（2 秒間隔、activate 呼ばない）→復帰検出で activate + park_cursor して再開。タイムアウト超過で中止（**実装済み**、ADR-008 参照）。前面判定・復帰の OS 境界は macOS が `NSWorkspace`（判定）/`osascript`（activate）、Windows が `GetForegroundWindow`（判定）/`SetForegroundWindow`+ALT タップ（`SendInput`、activate）（ADR-010） |
| 想定外ダイアログ | 一時停止・警告（**未実装・将来拡張**） |
| キャプチャ失敗（権限等） | 明示エラーで停止。運用手順で権限付与を案内 |
| OCR 失敗語 | 当該語スキップ、ページ処理は継続（画像は残るため検索性のみ劣化） |
| 途中クラッシュ | 増分保存 + チェックポイントから再開 |
| 終端誤検出 | タイル最大差分メトリクスで希釈排除（ADR-009）／既定 `stop_after=2`／必要なら増やす／`max_pages` で保護 |
| 再開時の PDF とチェックポイント不一致 | 起動時に突合し警告・安全側調停（データロス/重複を防ぐ） |
| 表示位置ズレ（アプリ再起動で先頭復帰等） | `last_page_sha` 照合で検出・警告。再開前に手動確認 |
| 1 ページも取得できず終端 | 空 PDF を生成せずエラー終了 |
| 縦書きで語順が乱れる | OCR 結果を読み順にソート（右列→左列・列内上→下） |
