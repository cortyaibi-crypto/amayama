# amayama スクショ撮影 自動化スタジオ

amayama の純正部品カタログ（図面ページ）を **1グレード＝1フォルダ・全画面・左上から順** にまとめて撮るための、静的HTMLツールです。

公開URL: https://cortyaibi-crypto.github.io/amayama/

## できること

| # | 機能 | 中身 |
|---|------|------|
| 01 | 担当の型式を決める | スプレッドシートを公開CSVとして読む / セルをコピペ / 手入力 |
| 02 | ワンクリック実行ファイル | 設定を埋め込んだ `.bat`（Windows）・`.command`（Mac）を保存。初回だけ Python と Chromium を自動導入 |
| 03 | セクション抽出 | グレードページのHTMLから、撮る順番とファイル名（`001_グループ-コード.png`）を確定 |
| 04 | 本数・単価計算 | 1グレード＝100円で報酬見込み、`150〜180枚` との差、想定グレード数との相違連絡文 |
| 05 | 進捗ボード | グレードごとの状態・枚数・完了日。フォルダ名の重複（＝1グレード1フォルダ違反）を警告 |
| 06 | 7日保管チェック | 完了日から保管期限を逆算し、残り日数を表示 |
| 07 | 納品チェックリスト | 仕様書の手順をチェック式で保持 |

入力した内容はブラウザの `localStorage` にだけ保存されます。サーバーもデータベースもなく、外部に送信しません。

## 撮影の仕組み

ブラウザのJavaScriptからは他サイトの画面を撮影できないため、撮影だけは手元のPCで動かします。
このページの 02 で設定を入れて「ワンクリック実行ファイルを保存」を押すと、次のことをする小さなスクリプトができます。

1. Python / Playwright / Chromium を用意（初回のみ・数分）
2. `amayama_auto.py` をこのサイトから取得
3. グレードページを開き、セクションリンクを並び順に収集
4. 1セクション＝1枚、`full_page` で連番保存
5. `retention_meta.json`（1週間保管の記録）と `manifest.csv` を出力
6. 保存フォルダを自動で開く

途中で reCAPTCHA が出たら**止まって人が解除する**設計です（自動突破・回避の機能はありません）。ページ間は既定1.5秒待ちます。
落ちても、もう一度実行すれば**続きから**撮ります。

## コマンドで直接使う場合

```bash
python amayama_auto.py \
  --grade-url "https://www.amayama.com/en/genuine-catalogs/epc/..." \
  --model "TOYOTA Mark2 JZX90" \
  --grade "JZX90" \
  --folder "JZX90" \
  --drive-url "https://drive.google.com/drive/folders/..." \
  --price 100
```

主なオプション: `--list-only`（一覧だけ）/ `--limit N`（動作確認）/ `--delay`（待ち時間）/ `--retention-days 7` / `--headless` / `--no-open`

## ファイル

- `index.html` … このツール本体（GitHub Pages で配信）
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
