# 詳細設計: パイプライン・状態遷移・終端判定

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-02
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
    loop pages < max_pages
        O->>C: capture(rect)
        C-->>O: image
        alt 直前と同一（変化なし）
            O->>O: 連続一致カウント++
            note over O: 連続 stop_after 回で終端 → break
            O->>W: turn_page(...)（送りのみ・追記しない）
        else 新規ページ
            O->>R: recognize(image, mode)
            R-->>O: OcrResult（bbox は元画像基準）
            O->>I: optimize(image, optimize)
            I-->>O: (optimized, scale)
            O->>O: bbox を scale で写像
            O->>I: to_jpeg_bytes(optimized, quality)
            O->>P: add_page(bytes, size, scaled_result)
            O->>K: record(pages, output_pdf)
            O->>W: turn_page(method, direction, point)
        end
    end
    O->>P: finalize(title, author)
    P-->>CLI: 検索可能 PDF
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
- 同一が **連続 `stop_after` 回**続いたら巻末確定（既定は 1。見開き等での誤終端が起きる書籍では増やす）。
- 併せて **`max_pages` 安全弁**：終端が検出されなくても上限で必ず停止（暴走・無限ループ防止）。
- 「同一判定」は `PageDetector.is_same_page`（差分比率 < 閾値）を用いる。閾値・`stop_after` は
  調整可能とし、既定で堅く（誤終端しにくく）する。

## 4. 安定待ち（アニメーション完了検出）

- 送り直後はページめくりアニメでフレームがブレる。連続フレームの差分が閾値以下に
  収束するまで待ってからキャプチャ対象を確定する（`PageDetector.is_stable`）。
- タイムアウトを設け、収束しない場合は最後のフレームを採用しつつ警告する。

## 5. 中断復帰

- 各ページ追記後に `Checkpoint.record(pages, output_pdf)` を書く。
- 再実行時は `pages_done()` を参照し、途中の PDF へ追記再開する
  （ストリーミングのため既生成ページの再 OCR は行わない）。
- 完了時（`finalize` 後）はチェックポイントを `clear()` してよい。

## 6. 異常系・堅牢性

```mermaid
flowchart TD
    A[ループ中] --> B{Kindle 前面?}
    B -- いいえ --> P[一時停止・警告]
    B -- はい --> C{想定外ダイアログ?}
    C -- はい --> P
    C -- いいえ --> D[通常処理継続]
    P --> E{復帰?}
    E -- はい --> D
    E -- いいえ --> F[停止・チェックポイント保持]
```

| 事象 | 対応 |
|------|------|
| Kindle 前面喪失 | 一時停止・警告。誤キャプチャ/誤送りを防ぐ |
| 想定外ダイアログ | 一時停止・警告 |
| キャプチャ失敗（権限等） | 明示エラーで停止。運用手順で権限付与を案内 |
| OCR 失敗語 | 当該語スキップ、ページ処理は継続（画像は残るため検索性のみ劣化） |
| 途中クラッシュ | チェックポイントから再開 |
| 終端誤検出 | `stop_after` を増やす／`max_pages` で保護 |
