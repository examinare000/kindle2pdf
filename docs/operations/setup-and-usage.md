# 運用文書: セットアップ・利用手順・トラブルシューティング

- 対象読者: 本アプリの利用者（開発者本人）
- 最終更新日: 2026-07-12
- 関連: `../prd/kindle2pdf-prd.md` / `../design/pipeline-and-states.md`

> 本アプリは**自分が所有する書籍を私的利用目的でアーカイブ**するためのもの。
> 生成物の配布・共有は行わない。

## 1. 前提環境

| 項目 | 内容 |
|------|------|
| OS | macOS（Apple Vision 利用のため必須） |
| Python | 3.12 以上 |
| パッケージ管理 | `uv` |
| 外部ツール | `cliclick`（クリック送りを使う場合。`brew install cliclick`） |
| 対象アプリ | Kindle for Mac |

## 2. 権限設定（TCC）

「システム設定 → プライバシーとセキュリティ」で、実行元（Terminal / iTerm / Python）に対し
以下を許可する。初回実行時に OS がダイアログを出す場合もある。

| 権限 | 用途 |
|------|------|
| 画面収録 | `screencapture` による画面取り込み |
| アクセシビリティ | `osascript`/`cliclick` によるキー送出・クリック |

## 3. セットアップ手順

| 手順 | 操作 |
|------|------|
| 1 | 依存を導入（`uv sync`） |
| 2 | 必要なら `cliclick` を導入（クリック送り利用時） |
| 3 | 上記 TCC 権限を付与 |

## 4. 利用手順

| 手順 | 操作 | 補足 |
|------|------|------|
| 1 | Kindle for Mac で対象書籍を開く | フルスクリーン/イマーシブ表示で UI を減らすと綺麗に取れる |
| 2 | 本文領域の座標を確認 | `Cmd+Shift+4` でドラッグ中に表示される「左上 x,y」と「幅×高さ」を控える |
| 3 | キャリブレーション | `uv run kindle2pdf calibrate --rect "x,y,w,h"`（必要に応じ `--display`）で矩形を保存 |
| 4 | 自動処理 | `uv run kindle2pdf run --mode vertical --title "書名"` 等で開始。書籍の綴じ方向（縦書き=vertical / 横書き=horizontal）に合わせる。**vertical 指定時は macOS Sonoma 以降必須** |
| 5 | 完了確認 | `output/<書名>.pdf` を PDF ビューアで開き、日本語（縦書き含む）検索・選択を確認 |

### 主なオプション（run）
| オプション | 意味 |
|-----------|------|
| `--mode vertical|horizontal` | 書籍の綴じ方向（vertical=右綴じ縦書き、`--turn-direction next` で左矢印を自動選択・macOS Sonoma以降必須 / horizontal=左綴じ横書き、次で右矢印）。OCR エンジンも自動決定（vertical=LiveText / horizontal=Vision） |
| `--turn key|click` / `--turn-direction next|prev` | ページ送り手段・論理方向（next=読み進める、prev=読み戻す。物理矢印キーは mode が自動決定） |
| `--click-point x,y` | クリック送りの座標（pt・グローバル）。`--turn click` 時は必須 |
| `--stop-after` / `--diff-threshold` | 終端の連続一致回数（既定 2）／同一判定の差分しきい値（既定 0.02） |
| `--focus-timeout` | フォーカス喪失時の自動復帰待機時間（秒、既定 60）。タイムアウト超過で中止（checkpoint 保持、再実行で追記再開） |
| `--title` / `--author` | PDF メタ・ファイル名（省略時はウィンドウから取得を試行、失敗時は `book`） |
| `--output-dir` | 出力先（既定 `./output`） |
| `--max-pages` | 上限安全弁（累積、既定 999） |
| `--optimize` / `--max-width` / `--grayscale` / `--jpeg-quality` | 画像最適化（未指定時はロスレスで原本忠実） |
| `--drop-last-page` / `--keep-last-page` | 書籍末尾の奥付ページをスキャン後に破棄（既定：破棄。奥付が無い書籍/部分スキャンでは `--keep-last-page`）。end-of-book 自然終了到達時のみ発火し、`--max-pages` 打ち切りでは無効 |

### compact コマンド（既存 PDF の圧縮）

既存の PDF を Kindle から再取得することなく、ゴミ除去と画像再エンコードで圧縮する。
用途: 以前に `run` で生成した PDF をサイズ削減したい場合に有用。

**基本用法:**
```bash
uv run kindle2pdf compact <入力PDF>
```

**主なオプション:**
| オプション | 意味 |
|-----------|------|
| `--output` | 出力先 PDF パス。省略時は in-place（入力ファイルを上書き）。**入力と同じパスは指定不可** |
| `--recompress / --no-recompress` | 画像を JPEG 再エンコードするか（既定: --recompress、有効時は画像圧縮+カラー/グレースケール変換） |
| `--jpeg-quality` | 再エンコード時の JPEG 品質 1-100（既定 80） |
| `--grayscale` | 再エンコード時にグレースケール化する（カラーは既定） |
| `--max-width` | 再エンコード時の最大幅（px）。省略時は元のサイズを保持 |

**実行例:** 1476MB の PDF を 59MB に圧縮
```bash
uv run kindle2pdf compact output/book.pdf --jpeg-quality 70 --max-width 800
```

**注意:**
- `--output` に入力と同じパスを指定すると、エラーメッセージが表示される。in-place 圧縮は `--output` を省略することで実行する。
- 圧縮開始前に元ファイルのバックアップを作成するか、`--output` で新規ファイルを指定することを推奨する。

## 5. 運用上の注意

- 実行中は Kindle を**前面のまま放置**するのが望ましい。前面喪失は自動検知・一時停止・自動復帰する
  ようになった（`../design/pipeline-and-states.md` §6、ADR-008）。ユーザーが意図的に他アプリを
  使う場合は受動ポーリング（activate 呼ばない）で待機し、focus が戻るまで自動再開待ち。タイムアウト
  は `--focus-timeout`（既定 60 秒）で調整可能。ダイアログ検知は未実装（将来拡張）。
- `calibrate` 後は Kindle ウィンドウを**移動・リサイズしない**（矩形がずれる）。
- 想定外動作時は `Ctrl+C` で停止。**同じ `--output-dir`・同じ書名**で再実行すると
  **チェックポイントから追記再開**される（チェックポイントは書名ごとに管理）。
  再開時はアプリが先頭に戻っている場合があるため、**再開前に手動で該当ページへ合わせ、
  1 ページ試し送りして表示位置を確認**する。最終ページ画像のハッシュ照合は「最終ページの
  二重追記防止」にのみ使われ、**表示位置の大ズレは自動検出されない**。
- 見開き等で早期終端する書籍では `--stop-after` を上げる。終端が来ない場合は `--max-pages` で保護する。
- AI へ読み込ませる用途では `--optimize --grayscale` でサイズを抑えると扱いやすい
  （原本忠実性を優先するなら最適化なしのロスレスが既定）。
- 完成後は Preview.app 等で**日本語（縦書き含む）を実際に検索・選択できること**を確認する。

## 6. トラブルシューティング

| 症状 | 原因の候補 | 対処 |
|------|-----------|------|
| 起動直後に osascript エラー -1728（`application "Kindle"を取り出すことはできません`） | Kindle アプリのバンドル名差異（新: `Amazon Kindle.app` / 旧: `Kindle.app`） | v0.2.2 以降は両名を順に試すため自動解決。旧版で発生する場合はアプリの再インストールを確認 |
| キャプチャが真っ黒/空 | 画面収録の権限未許可 | 実行元に画面収録を許可し再起動 |
| ページが送られない | アクセシビリティ未許可 / `cliclick` 未導入 | 権限付与、`brew install cliclick` |
| すぐ終端して数ページで止まる | （修正済み）フォーカス喪失・オーバーレイ起因の送り空振り。または差分が小さく同一と誤判定 | Kindle が前面か確認（自動復帰するようになった）、また必要なら連続一致閾値を上げる、矩形を本文中心に絞る |
| いつまでも止まらない | 終端が検出できない | `--max-pages` を設定（安全弁） |
| PDF で文字検索できない（特に縦書き） | テキスト層の挿入不備 / 旧版での縦書き未対応 | v0.2.3 以降では vertical モードで LiveText 使用。旧版(≤0.2.2)で生成した縦書き PDF は検索不可（Vision は縦書き非対応）→ v0.2.3 以降で再生成 |
| テキスト位置が本文とズレる | px→pt 倍率の不整合（キャプチャ px と領域 pt の対応） | 領域が正しいか確認（テキスト層は OCR 画像 px → ページ pt 倍率で配置） |
| 途中で落ちた | クラッシュ・中断 | 同じ `--output-dir`・同じ書名で再実行し追記再開（起動時に PDF とチェックポイントを突合）。完了済みの本はチェックポイントが自動削除されるため新規扱い |
| 縦書きで抽出テキストの順序が乱れる | OCR 語順 / mode 指定誤り | 本アプリは読み順ソート済み（右列→左列→列内上→下）。乱れる場合は `--mode vertical` を確認 |
| `--mode vertical` で ImportError（ocrmac） | macOS Sonoma 未満（LiveText 非対応） | 縦書き OCR は macOS Sonoma 以降必須。OS をアップデートするか、該当書籍は `--mode horizontal` で読み込み |
| （Windows）Kindle for PC のウィンドウが見つからない（`activate()` で RuntimeError） | プロセス名が既定の `kindle.exe` と異なる、または Kindle for PC が起動していない | Kindle for PC を起動してから再実行。実行ファイル名が異なる場合は既定の `exe_names` と一致するか確認（実機検証対象） |
| （Windows）winocr で日本語が認識されない/言語パック関連のエラー | 日本語 OCR 言語パック未導入 | §7.2 の手順で確認し、未導入なら管理者権限の PowerShell で `Add-WindowsCapability -Online -Name "Language.OCR~~~ja-JP~0.0.1.0"` を実行 |
| （Windows）`--mode vertical` で「yomitoku が未インストール」エラー | `vertical-win` extra を sync していない | `uv sync --extra vertical-win` を実行（torch 込みで数 GB のダウンロードが発生） |

## 7. Windows (Kindle for PC)

macOS 版（§1〜§6）とは別マシン・別 OS での運用を前提とする（ADR-010: キャリブレーション値は
OS 間で使い回せない）。以下は Windows 固有の前提・セットアップ・注意事項。

### 7.1 前提環境

| 項目 | 内容 |
|------|------|
| OS | Windows 11 |
| Python | 3.12 以上 |
| パッケージ管理 | `uv` |
| 対象アプリ | Kindle for PC 2.x（通常の Win32 ウィンドウ・Qt/webview 製。UWP/Store 版ではない） |

### 7.2 セットアップ

1. 依存を導入する。
   - 横書き書籍のみ利用する場合: `uv sync`（winocr・mss を含む既定構成。yomitoku/torch は導入しない）
   - 縦書き（右綴じ）書籍も利用する場合: `uv sync --extra vertical-win`
     - yomitoku が torch に依存するため、CPU 版 torch を含め合計で数 GB のダウンロード・
       ディスク使用が発生する
     - 初回の縦書きページ認識時に、yomitoku のモデルファイルが Hugging Face Hub から
       自動ダウンロードされる（要ネットワーク接続）
2. 日本語 OCR 言語パックを確認・導入する。
   - 確認（**管理者権限不要**）:
     ```powershell
     uv run python -c "import winocr; print([l.language_tag for l in winocr.OcrEngine.available_recognizer_languages])"
     ```
     出力に `ja` が含まれていれば導入済み。
   - 未導入の場合、**管理者権限**の PowerShell で以下を実行する:
     ```powershell
     Add-WindowsCapability -Online -Name "Language.OCR~~~ja-JP~0.0.1.0"
     ```
3. macOS の TCC（画面収録・アクセシビリティ）に相当する権限設定は**不要**。Windows には
   同種のプリフライト確認機構が存在しないため、追加の権限付与作業はない。

### 7.3 キャリブレーション座標の計測

- Windows 版の座標は**物理 px・仮想スクリーン座標**（マルチモニタ構成での負座標を許容）。
  macOS の pt とは単位が異なるため、**mac 用に取得した `calibration.json` の値を Windows で
  そのまま使い回すことはできない**（ADR-010: OS ごとに個別取得する運用を前提とする）。
- 計測方法の例: PowerToys の「Mouse Utilities」（カーソル座標のオーバーレイ表示）や、任意の
  スクリーンショットツールで Kindle for PC の本文領域の左上座標・幅・高さを控える。
- 150% 等の DPI スケーリング環境でも、CLI 起動時に `bootstrap_platform()` が Per-Monitor-V2
  DPI awareness を設定するため、計測・キャプチャ・ウィンドウ矩形の基準はすべて物理 px で
  一致する。DPI awareness が未設定のままだと、スケーリングされた論理 px 値と物理 px 値が
  ずれ、計測した座標とキャプチャ結果が食い違う。
