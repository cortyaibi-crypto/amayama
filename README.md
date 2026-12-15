# amayama 図面スクショ自動撮影ツール

amayama の純正部品カタログ（図面ページ）を **1グレード＝1フォルダ・全画面・左上から順** にまとめて撮るためのツールです。
むずかしい設定はありません。**ページを開いて、大きなボタンを押すだけ**で使えます。

公開URL: https://cortyaibi-crypto.github.io/amayama/

## いちばんかんたんな使い方（ド素人向け・入力もコピペもなし）

1. 公開ページの **「⬇ 自動撮影ツールをダウンロード（Windows用）」** を押す
2. 保存された `amayama-auto.bat` を **ダブルクリック**（Windowsの警告が出たら「詳細情報」→「実行」）
3. ブラウザが開くので、**車種 → 型式 → グレード** をクリックして図面一覧を開き、黒い画面に戻って **Enter**
4. あとは自動。途中で reCAPTCHA が出たときだけ、画面で認証して Enter
5. 終わると `~/amayama_shots/<グレード名>/` が自動で開きます（`001_xxx.png` の連番）
6. そのフォルダを Google Drive に入れて完了。**1週間（7日）は手元から消さない**

URLを貼る欄も、車種を打つ欄もありません。型式・グレード名・図面のリストは、開いているページから自動で読み取ります。

## 画面の構成

| ファイル | 役割 |
|---|---|
| `index.html` | かんたん画面。大きなボタンひとつ＋3ステップだけ。管理者向けの細かい機能は下部の折りたたみの中 |
| `advanced.html` | くわしい画面（100円／グレードの計算、相違の連絡文、スプレッドシート取り込み、進捗ボード、7日保管チェック、納品チェックリスト） |
| `amayama_auto.py` | 撮影スクリプト本体（単体でもダウンロード可） |

入力した内容はブラウザの `localStorage` にだけ保存されます。サーバーもデータベースもなく、外部に送信しません。

## 撮影の仕組み

ブラウザのJavaScriptからは他サイトの画面を撮影できないため、撮影だけは手元のPCで動かします。
`index.html` の大きなボタンで保存される小さなファイル（Windows: `.bat` / Mac: `.command`）が、次のことをします。

1. Python / Playwright / Chromium を用意（初回のみ・数分。2回目からは即起動）
2. `amayama_auto.py` をこのサイトから取得
3. Chromium を開いて、人が車種 → 型式 → グレード を選ぶ
4. Enter を合図に、型式・グレード名・セクションリンクを **ページから自動で読み取る**
5. 1セクション＝1枚、`full_page` で連番保存
6. `retention_meta.json`（1週間保管の記録）と `manifest.csv` を出力
7. 保存フォルダを自動で開く

途中で reCAPTCHA が出たら**止まって人が解除する**設計です（自動突破・回避の機能はありません）。ページ間は既定1.5秒待ちます。
落ちても、もう一度実行すれば**続きから**撮ります。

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
```

主なオプション: `--out DIR` / `--folder NAME` / `--list-only`（一覧だけ）/ `--limit N`（動作確認）/ `--delay`（待ち時間）/ `--retention-days 7` / `--headless` / `--no-open`

## ファイル

- `index.html` … かんたん画面（GitHub Pages で配信）
- `advanced.html` … くわしい画面（計算・連絡文・進捗ボード）
- `amayama_auto.py` … 撮影スクリプト（単体でもダウンロード可）

## 公開の仕組み

GitHub Pages の公開元は **`gh-pages` ブランチ**（`/`）です。更新するときは `main` と `gh-pages` の両方に同じ内容を push してください。

```bash
git push origin main
git push origin main:gh-pages
```

## 注意

- サイトの利用規約と、依頼された枚数・納期を守って使ってください。
- 1グレード1フォルダを崩さないこと。混ざると撮り直しになります。
- 画像は最低1週間は手元に保管（`retention_meta.json` が目安）。
- このリポジトリには、特定の個人・取引先・スプレッドシートID・DriveフォルダURLなどの実データを含めていません。
