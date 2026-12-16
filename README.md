# amayama 図面スクショ自動撮影ツール 👹 鬼強化版

amayama の純正部品カタログ（図面ページ）を **1グレード＝1フォルダ・全画面・左上から順** にまとめて撮るためのツールです。
むずかしい設定はありません。**ページを開いて、大きなボタンを押すだけ**で使えます。

公開URL: https://cortyaibi-crypto.github.io/amayama/

## いちばんかんたんな使い方（入力もコピペもなし）

1. 公開ページのダウンロードボタンを押す（Windows: `amayama-auto.bat` / Mac: `amayama-auto.command`）
2. 保存されたファイルを **ダブルクリック**（Windowsの警告が出たら「詳細情報」→「実行」）
3. ブラウザが開くので、**車種 → 型式 → グレード** をクリックして図面一覧を開き、黒い画面に戻って **Enter**
4. あとは自動。途中で reCAPTCHA が出たときだけ、画面で認証して Enter（自動突破はしません）
5. 終わると `~/amayama_shots/<グレード名>/` が自動で開きます（`001_engine-1101.png` のような連番）
6. そのフォルダを Google Drive に入れて完了。**1週間（7日）は手元から消さない**

型式・グレード名・図面リストは開いているページから自動で読み取ります。
途中で止まっても、もう一度実行すれば**続きから**撮ります（撮影済みは上書きしません）。

## 画面の構成

| ファイル | 役割 |
|---|---|
| `index.html` | かんたん画面＋管理機能（キュー連続撮影・進捗ボード・計算・連絡文・保管期限・納品チェック）を1画面に統合。「先に情報を入れておく」内に穏やかモード切替（既定ON、OFF時は注意表示）と、「ロボット判定で止まったとき（診断）」の切り分け案内あり |
| `advanced.html` | 旧くわしい画面のURL互換用。`index.html#admin` へリダイレクト（旧データは自動移行） |
| `amayama_auto.py` | 撮影エンジン本体（単体でもダウンロード可） |
| `build_index.py` | `amayama_auto.py` を編集した後、`index.html` 埋め込みを同期する |
| `tests/` | ユニットテスト＋撮影フロー統合テスト＋JS挙動テスト |

入力した内容はブラウザの `localStorage` にだけ保存されます。サーバーもデータベースもなく、外部に送信しません。
旧画面の保存データ（`ayama.simple.v1` / `ayama.studio.v1` / `ayama.theme`）は初回表示時に自動で引き継ぎます。

## 鬼強化ポイント（現行版との互換を保ったまま）

### 互換性（壊していないもの）
- 保存先 `~/amayama_shots/<グレード名>/`、ファイル名 `001_<group>-<code>.png`
- EPCセクション抽出ルール（グレードURL配下・末尾が数字コード・DOM順・重複なし）
- `retention_meta.json`（現行フィールドを全て含む上位互換）/ `manifest.csv`（先頭7列は現行と同じ見出し・並び）
- `sections_<グレード名>.csv` / `failed.csv`、引数 `--grade-url --model --grade --out --folder --drive-url --price --delay --limit --list-only --retention-days --headless --no-open`
- ランチャーは現行どおり Pages から最新の `amayama_auto.py` を取得する

### ロボット判定対策（正規の範囲内・v2.1）
- **専用ブラウザプロファイル**（既定 `~/.amayama-auto/profile`）にCookie/セッションを保持。人が一度通したロボット確認やログイン状態が次回以降も残る。納品フォルダには混ざらない（配下指定は拒否）。`--profile-dir` / `--no-persistent` で変更可
- **穏やかモードが既定ON**: 間隔5秒以上・並列1固定・再試行は最大2回（基準5秒）・描画待ちスクロール少なめ。実機でロボット判定が出たため、速さより判定されないことを優先した。従来動作は `--no-gentle` を明示
- **ブロック時は即停止**: 403/429や解除できないロボット確認では再試行で叩き続けず、残りのキューも含めて止める。理由（HTTPステータス・判定画面の有無）と切り分け案内を `report.txt/html`（取得前なら保存先直下の `blocked_diagnostic.txt/json`）に残す。撮影済みは保持され、時間を置いて再実行すれば続きから
- 開始時に「通常のChromeで開けるか」の切り分け案内を表示（画面の「ロボット判定で止まったとき（診断）」にも同じ案内あり）。通常のChromeでも判定される場合は回線/IP側の制限の可能性が高く、ツール側では直せない
- 画面の穏やかモード切替はランチャー設定（`gentle` / `persistent` / `captcha_attempts`）としてPython側へ渡る。旧画面の保存データでも既定ON

### 速度・安定性
- 固定sleep依存を減らし、描画完了待ち（ネットワーク静止・画像ロード完了・フォント・遅延読み込みスクロール）で撮影
- ブロック以外の失敗は指数バックオフ＋ジッタで自動再試行
- 原子的ファイル置換＋ `manifest.json` で、途中終了しても確実に再開。撮影済みは上書き・重複させない
- 複数グレードのキュー連続処理（CSV / スプレッドシート貼り付けTSV / JSON）。シートの列位置（型式・グレード・F列Drive）にも対応
- 並列タブは設定可能（最大3。穏やかモードでは1固定）。並列でも全体の最小間隔は守る
- ランチャーは最新版取得に失敗しても、埋め込み版でそのまま実行できる（オフライン耐性）
- 設定は base64 でランチャーに渡すため、引用符・日本語・特殊文字で壊れない

### 品質保証
- 空白／真っ白・極小画像を自動検出して再撮影キューへ（図面特有の白黒2色は空白と誤判定しない）
- 重複画像をハッシュで検出し、1回再撮影して確認（本当に同じ図面なら記録して受け入れる）
- `manifest.json` / `manifest.csv` / 完了レポート（`report.html` / `report.txt`）を自動生成
- 納品チェック自動判定（枚数一致・空白なし・重複なし・命名形式・保管記録）
- `--zip` で完了後にフォルダをzip化

### 安全性
- ファイル名サニタイズ（Windows予約名・禁止文字・長さ）、パストラバーサル防止
- URL検証（amayamaドメイン以外・認証情報入りURLを拒否。`--allow-other-domain` で明示許可のみ）
- reCAPTCHA 自動突破は入れていません。人が解除して Enter

## コマンドで直接使う場合

```bash
# かんたんモード（URLの入力なし。ブラウザで選んで Enter）
python amayama_auto.py

# URLが決まっている場合
python amayama_auto.py \
  --grade-url "https://www.amayama.com/en/genuine-catalogs/epc/..." \
  --model "TOYOTA Mark2 JZX90" \
  --grade "JZX90-ATPQF" \
  --drive-url "https://drive.google.com/drive/folders/..." \
  --price 100

# キュー連続処理（CSV/TSV/JSON）
python amayama_auto.py --queue queue.csv --zip

# 既存フォルダの納品チェックだけ
python amayama_auto.py --verify-only ~/amayama_shots/JZX90-ATPQF
```

主な追加オプション: `--queue` / `--queue-text` / `--workers`（並列、既定1）/ `--gentle`・`--no-gentle`（穏やかモード、既定ON）/ `--profile-dir` / `--no-persistent` / `--captcha-attempts`（解除確認回数、既定2）/ `--retries` / `--scale`（解像度倍率、既定1）/ `--zip` / `--hide-banners` / `--dry-run-html`（抽出だけ確認）/ `--make-launcher bat|command`

終了コード: `0`=納品OK / `2`=要確認・失敗あり（再実行で続きから）/ `3`=セクションが見つからない / `4`=ブロックで停止（時間を置いて再実行）

## 開発・テスト

```bash
python3 -m unittest discover -s tests   # Python 47件（実サイトにはアクセスしない）
node tests/index_js.test.mjs            # 画面JSの挙動テスト
python3 build_index.py                  # amayama_auto.py 編集後は必ず実行
```

`index.html` には `amayama_auto.py` が base64 で埋め込まれています（ランチャーのフォールバック用）。
編集後に `build_index.py` を忘れるとテストが同期漏れを検出します。

## 公開の仕組み

GitHub Pages の公開元は **`gh-pages` ブランチ**（`/`）です。更新するときは `main` と `gh-pages` の両方に同じ内容を push してください。

```bash
git push origin main
git push origin main:gh-pages
```

## 注意

- サイトの利用規約と、依頼された枚数・納期を守って使ってください。穏やかモード（既定ON、間隔5秒以上）を安易に切らないこと。ロボット判定が出たら繰り返し実行せず、時間を置くこと。
- 1グレード1フォルダを崩さないこと。混ざると撮り直しになります。
- 画像は最低1週間は手元に保管（`retention_meta.json` の `delete_after` が目安）。
- このリポジトリには、特定の個人・取引先・スプレッドシートID・DriveフォルダURLなどの実データを含めていません。
