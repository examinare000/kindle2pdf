# 詳細設計: アーキテクチャ

- 対象読者: 開発者・AI エージェント
- 最終更新日: 2026-07-12
- 関連: `../prd/kindle2pdf-prd.md` / `../tech/data-contracts.md` / `modules.md` / `pipeline-and-states.md`

## 1. 方針

- **ストリーミング一体型パイプライン**: キャプチャしながら逐次 OCR・PDF 追記する。
  中間画像を大量に溜めず、軽量チェックポイントで中断復帰性を担保する。
- **境界防御**: OS 依存部（画面取込・ウィンドウ操作）と OCR 部をインターフェースで分離。
  純粋ロジック（差分/最適化/PDF/チェックポイント/オーケストレーション）を単体テスト可能にする。
- **依存注入**: `Orchestrator` は全依存を注入で受け取り、テストでは Fake/スタブへ差し替える。
- **単方向依存**: CLI → Orchestrator → 各モジュール。モジュールは互いに直接依存しない
  （共有するのは `models` の値型のみ）。

## 2. コンポーネント構成

```mermaid
flowchart TD
    CLI[cli: calibrate / run] --> ORCH[Orchestrator]
    CLI --> CAL[Calibrator]
    CAL --> CS[ConfigStore]
    CLI --> CS
    CLI --> PF[platform_factory]

    ORCH --> CAP[画面キャプチャ]
    ORCH --> DET[PageDetector]
    ORCH --> OCR[OcrEngine 抽象]
    ORCH --> OPT[ImageOptimizer]
    ORCH --> PDF[PdfWriter]
    ORCH --> WIN[ウィンドウ制御]
    ORCH --> CP[Checkpoint]

    PF -. darwin .-> CAPM[ScreenCapturer]
    PF -. win32 .-> CAPW[WindowsScreenCapturer]
    CAP -.実装.-> CAPM
    CAP -.実装.-> CAPW

    PF -. darwin .-> WINM[WindowController]
    PF -. win32 .-> WINW[WindowsWindowController]
    WIN -.実装.-> WINM
    WIN -.実装.-> WINW

    OCR -.実装.-> AV[AppleVisionEngine]
    OCR -.実装.-> WOCR[WindowsOcrEngine]
    OCR -.テスト.-> FAKE[FakeOcrEngine]
    PF -. darwin .-> AV
    PF -. win32 .-> WOCR

    CAPM -. Quartz in-process .-> CG[CGDisplayCreateImageForRect]
    WINM -. subprocess .-> OSMAC[osascript / cliclick]
    AV -. 遅延import .-> VIS[ocrmac / Apple Vision]

    CAPW -. mss .-> MSS[mss.MSS]
    WINW -. ctypes .-> WIN32API[user32 / dwmapi / SendInput]
    WOCR -. 遅延import .-> WINOCR[winocr / Windows.Media.Ocr]
    WOCR -. 遅延import・vertical-win extra .-> YOMI[yomitoku]

    PDF --> FITZ[PyMuPDF]
    OPT --> PIL[Pillow]

    subgraph 値型のみ共有
        MODELS[models: Rect / OcrResult / 各Config]
    end
```

## 3. レイヤと責務境界

| レイヤ | 構成 | 役割 | 副作用 |
|--------|------|------|--------|
| インターフェース | `cli` | 引数解釈・依存結線・起動 | 標準入出力 |
| プラットフォーム分岐 | `platform_factory` | 実行時に darwin/win32 の具象実装を選択・DPI awareness 初期化（win32 のみ） | なし（各具象の生成・初期化のみ） |
| 調整 | `orchestrator` | ループ制御・終端/重複判定の適用・チェックポイント | なし（依存に委譲） |
| ドメインロジック | `page_detector`, `image_optimizer`, `pdf_writer`, `checkpoint`, `calibrator`, `config_store`, `models`, `ocr/base`, `window_utils`, `ocr/reading_order` | 純粋処理・永続化（`window_utils`・`ocr/reading_order` は mac/win 両実装が共有する純粋関数） | ファイル I/O（限定） |
| 外部境界（macOS） | `screen_capturer`, `window_controller`, `ocr/apple_vision` | OS API（Quartz・osascript/cliclick）・OCR（Apple Vision/LiveText）の呼び出し | Quartz・subprocess・GPU/OCR |
| 外部境界（Windows） | `screen_capturer_win`, `window_controller_win`, `ocr/windows_ocr` | OS API（mss・ctypes 経由の user32/dwmapi/SendInput）・OCR（winocr/yomitoku）の呼び出し | mss・ctypes（Win32 API）・GPU/OCR |

**依存方向の原則**: 外部境界とドメインロジックは `models` の値型にのみ依存する。
`orchestrator` は具象ではなくインターフェース（`OcrEngine`、および各モジュールが満たす
メソッド契約）に依存し、`cli` が `platform_factory` 経由で具象を注入する。

## 4. 主要な設計判断（詳細は ADR 参照）

| 項目 | 決定 | ADR |
|------|------|-----|
| 実装言語 | Python 中心 | `../adr/004-implementation-language.md` |
| OCR エンジン | Apple Vision（既定）・抽象化して将来拡張 | `../adr/001-ocr-engine.md` |
| 実行モデル | ストリーミング一体 + 軽量チェックポイント | `../adr/002-execution-model.md` |
| PDF 形式 | 検索可能 PDF（画像 + 不可視テキスト層） | `../adr/003-pdf-format.md` |
| キャプチャ方式 | デスクトップアプリ画面キャプチャ + キー/クリック送り | `../adr/005-capture-approach.md` |
| プラットフォーム分離 | 兄弟モジュール + `platform_factory` による実行時振り分け（ctypes・mss 採用、pywin32 不採用） | `../adr/010-windows-platform-support.md` |
| Windows OCR エンジン | winocr（横書き）+ yomitoku（縦書き、torch 依存のため optional extra `vertical-win`） | `../adr/011-windows-ocr-engines.md` |

## 5. 品質特性への対応

| 品質特性 | 実現手段 |
|----------|----------|
| テスト容易性 | 副作用を外部境界に局所化し、ロジックを純粋関数/注入で分離 |
| 堅牢性 | 終端の連続一致確定 + 上限安全弁 + 空 PDF 防止（前面/ダイアログ監視による自動一時停止は**現バージョン未実装**・将来拡張。`pipeline-and-states.md` §6） |
| 復帰性 | チェックポイントに追記済みページ数を記録し途中再開 |
| 拡張性 | `OcrEngine` 抽象により OCR 実装を差し替え可能 |
| 移植性 | OS 依存コマンドと座標変換を専用モジュールへ隔離 |
