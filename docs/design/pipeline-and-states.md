# 詳細設計: パイプライン・状態遷移・終端判定

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-06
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
    loop pages_done_at_start + local < max_pages
        O->>C: capture(region)
        C-->>O: image（px。Retina では pt×backing_scale）
        alt 直前と同一（変化なし）
            O->>O: 連続一致カウント++
            note over O: 連続 stop_after 回で終端 → break
            O->>W: turn_page(...)（送りのみ・追記しない）
        else 新規ページ
            O->>R: recognize(image, mode)
            R-->>O: OcrResult（読み順ソート済み・bbox は px）
            O->>I: to_bytes(image, optimize)
            note over I: 無効=ロスレスPNG / 有効=縮小・モノクロ・JPEG
            I-->>O: (bytes, format)
            O->>P: add_page(bytes, page_pt=領域pt, result, ocr_px=image実寸)
            note over P: px→pt 倍率でテキスト層配置・増分保存
            O->>K: record(pages, output_pdf, last_page_sha)
            O->>W: turn_page(method, direction, click_point)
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
- 「同一判定」は `PageDetector.is_same_page`（差分比率 < `diff_threshold`）を用いる。
  `stop_after`・`diff_threshold` は `RunConfig`/CLI（`--stop-after` / `--diff-threshold`）で調整可能。
- 白紙・章扉・見開き演出など「連続してほぼ同一」になりうる箇所で誤終端しないよう、既定を堅くする。

## 4. 安定待ち（アニメーション完了検出）

- 送り直後はページめくりアニメでフレームがブレる。一定間隔でポーリングし、連続フレームの
  差分が `diff_threshold` 以下に収束するまで待ってからキャプチャ対象を確定する（`PageDetector.is_stable`）。
- パラメータ（内部定数・調整可）: ポーリング間隔、最小サンプル数、収束に要する連続一致数（≥2）、タイムアウト。
- **中間フレーム誤検出の対策**: 安定確定後にもう 1 回追加キャプチャして再検証する二段階チェックを行う
  （ページめくり途中の混在描画を「安定」と誤認しないため）。
- タイムアウト時は最後のフレームを採用しつつ警告する（ローディング未完了の可能性を運用で認識）。

## 5. 中断復帰

- 各ページ追記後に PDF を増分保存し、`Checkpoint.record(pages, output_pdf, last_page_sha)` を書く。
- 再実行時は起動時に **`Checkpoint.pages_done()` と 既存 PDF の `PdfWriter.page_count()` を突合**し、
  不一致なら警告して安全側に調停する（データロス・重複を検出できるようにする）。
- `last_page_sha`（最後に追記したページ画像のハッシュ）は再開時の **重複防止** に使う。追記直後・
  ページ送り前にクラッシュした場合、再開直後のフレームは最後に追記したページと同一になる。これを
  `last_page_sha` と照合し、一致すれば「送りが未完」とみなして**再追記せずページ送りして続行**する
  （最後のページの二重追記を防ぐ）。
- 大きな表示位置ズレ（アプリ再起動で先頭に戻る等）は、ハッシュ一致/不一致だけでは「正常な 1 ページ
  前進」と区別できないため自動判定しない。運用手順（再開前に手動でページを合わせ 1 ページ試し送りで
  確認）で担保する。
- 追記再開ではストリーミングのため既生成ページの再 OCR は行わない。
- 完了時（`finalize` 成功後）はチェックポイントを `clear()` する（同一出力先・同一書名の
  次回実行が前回の `pages_done` / `last_page_sha` を引き継がないようにする）。

## 6. 異常系・堅牢性

> ※ 下図の「Kindle 前面喪失検知」「想定外ダイアログ検知」による自動一時停止は
> **現バージョン未実装（将来拡張）**。現状は Kindle が前面である前提で運用し、
> 運用手順（`operations/setup-and-usage.md`）で担保する。実装済みの堅牢性は
> 終端の連続一致＋`max_pages` 安全弁、増分保存＋再開整合性検証、0 ページ防止、
> 外部コマンド失敗時の CLI エラー化（生トレースバック抑止）。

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
| Kindle 前面喪失 | 一時停止・警告。誤キャプチャ/誤送りを防ぐ（**未実装・将来拡張**。上記注記参照） |
| 想定外ダイアログ | 一時停止・警告（**未実装・将来拡張**。上記注記参照） |
| キャプチャ失敗（権限等） | 明示エラーで停止。運用手順で権限付与を案内 |
| OCR 失敗語 | 当該語スキップ、ページ処理は継続（画像は残るため検索性のみ劣化） |
| 途中クラッシュ | 増分保存 + チェックポイントから再開 |
| 終端誤検出 | 既定 `stop_after=2`／必要なら増やす／`max_pages` で保護 |
| 再開時の PDF とチェックポイント不一致 | 起動時に突合し警告・安全側調停（データロス/重複を防ぐ） |
| 表示位置ズレ（アプリ再起動で先頭復帰等） | `last_page_sha` 照合で検出・警告。再開前に手動確認 |
| 1 ページも取得できず終端 | 空 PDF を生成せずエラー終了 |
| 縦書きで語順が乱れる | OCR 結果を読み順にソート（右列→左列・列内上→下） |
