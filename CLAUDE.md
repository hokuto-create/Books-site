# 本棚（Books-site）— 公開のサイト

自分用に、本のページの写真から作った PDF を取っておくサイト。GitHub Pages（main の直下）で公開する。

## 仕組み
- このリポジトリは公開。本の中身・書名は平文で置かない（コミットしない）。コミットメッセージ・PR の本文にも書名や中身を書かない（冊数・ページ数ならよい）
- 元データ（ページの写真・本の一覧 `books.json`・合言葉 `site_key.txt`）は private のリポジトリ `hokuto-create/Books`（このリポジトリの隣に `Books` か `books` で clone。場所は環境変数 `BOOKS_DATA` でも変えられる）。作業するセッションには Books も足す（add_repo）
- 合言葉をチャットや公開の場所に書かない
- `build.py` が合言葉から鍵を作り（PBKDF2-SHA256・60万回。salt `books:site-key:v1`）、本ごとの PDF と本の一覧を AES-GCM で暗号にする
  - 本の PDF → `lock/<印>-<n>.bin`（印は鍵から作る16桁。書名は分からない。20MB ごとに分ける。Cloudflare Pages に移しても置ける大きさ）
  - 本の一覧 → `lock/catalog.json`（ページ `index.html` にも埋め込む）
  - 中身が同じなら暗号も同じ（作り直しても版が変わらない）
- ページは `page.html` が元で、`build.py` が `index.html` を作る（`index.html` を手で編集しない）。`APP_VERSION`（中身のハッシュ）は自動で入る
- ページでは最初に合言葉を1回入れると、その端末に鍵を覚える（`books-site-key`）。本を押すと読み込んで復号し、「開く」「保存」「ノートアプリなどに送る」（共有）を出す
- Books がないセッションで作り直したときは、前に作った暗号（`lock/`）のままページを作る（「注意」が出る）

## 公開の場所
- 今は GitHub Pages（https://hokuto-create.github.io/Books-site/）。そのためこのリポジトリは公開
- あとで Cloudflare Pages（〇〇.pages.dev）などに移せる。ページは相対パスだけで作っているので、中身はそのままでよい。移したらこのリポジトリを private にしてよい
- 移すと URL が変わるので、端末ごとに合言葉を1回入れ直し、ホーム画面のアイコンも作り直す（鍵は URL のドメインごとに覚えるため）

## 写真から本を作る
- ユーザーが本のページの写真をチャットで送る。写真は `/root/.claude/uploads/<セッションの id>/` に、元の解像度・撮った時刻（EXIF）のまま入る（ファイル名は `<印>-image.png` などに変わる。元の名前はメッセージに出る）
- 新しい本：`python3 build.py add <本のid> <写真…> --title 書名 [--author 著者] [--gray]`（id は半角英小文字・数字・ハイフン。`--gray` は白黒で小さく）
- 同じ本の続き：`python3 build.py add <本のid> <写真…>`（ページの番号は続きから）
- 並びは、全部の写真に撮った時刻があればその順、なければファイル名の順。足したあと、出たページ順を写真で確かめる（違っていたら Books の `pages/<id>/` の番号を直す）
- 写真は向きを直し、長い辺 2000px・JPEG に縮めて Books の `pages/<id>/0001.jpg…` に保存（位置情報などの EXIF は消える）。PDF はページの幅が A4、高さは写真の縦横比
- そのあと `python3 build.py` → Books とこのリポジトリの両方をコミット・push

## Git
- Books（private）とこのリポジトリの両方に、作業ブランチでコミット・push し、PR を作って main にマージまで行う
