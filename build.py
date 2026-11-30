"""本棚（Books）：本のページの写真から PDF を作り、鍵付き（暗号）にして公開のサイトに載せる。

  python3 build.py add <本のid> <写真…> [--title 書名] [--author 著者]   写真をページとして足す（元データ側に保存）
  python3 build.py                                                     PDF を作って暗号にし、index.html を作り直す

元データ（写真・本の一覧・合言葉）は private のリポジトリ Books に置く（このリポジトリの隣に clone。場所は環境変数 BOOKS_DATA でも変えられる）。
このリポジトリ（公開）には、暗号にしたもの（lock/）とページ（index.html）だけが入る。書名もファイル名も暗号の中にしか出ない。
"""
import base64, hashlib, hmac, html, json, os, pathlib, re, sys, unicodedata, datetime

BASE = pathlib.Path(__file__).parent
DATA = pathlib.Path(os.environ.get("BOOKS_DATA") or next((d for d in (BASE.parent / "Books", BASE.parent / "books") if d.exists()), BASE.parent / "Books"))
LOCK = BASE / "lock"
SALT, ITER = "books:site-key:v1", 600000  # 合言葉から鍵を作るとき（PBKDF2-SHA256）。変えると全端末で入れ直しになる
CHUNK = 20 * 1024 * 1024   # 暗号のファイルを分ける大きさ（GitHub は 1ファイル 100MB まで。Cloudflare Pages に移すときは 25MB まで）
MAX_SIDE = 2000            # ページの写真の長い辺（px）。文字が読める大きさで、ファイルを小さく
JPEG_Q = 82
A4_W = 595.28              # PDF のページの幅（pt）＝A4 の幅。高さは写真の縦横比


def die(msg):
    raise SystemExit("エラー: " + msg)


# ---------- 鍵・暗号（ページの JS と同じ作り方） ----------
_key = None
def site_key():
    global _key
    if _key is None:
        f = DATA / "site_key.txt"
        if not f.exists():
            die(f"合言葉のファイル {f} がありません（private のリポジトリ Books を隣に置いてください）")
        pw = re.sub(r"[\s\-‐-―ー]", "", unicodedata.normalize("NFKC", f.read_text(encoding="utf-8")).lower())
        if len(pw) < 10:
            die("合言葉が短すぎます（10文字以上）")
        _key = hashlib.pbkdf2_hmac("sha256", pw.encode(), SALT.encode(), ITER, 32)
    return _key


def encrypt(data):
    """AES-GCM。初期化ベクトルは中身から決める（中身が同じなら暗号も同じ＝作り直しても版が変わらない）"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = site_key()
    iv = hmac.new(hmac.new(key, b"iv", hashlib.sha256).digest(), data, hashlib.sha256).digest()[:12]
    return iv, AESGCM(key).encrypt(iv, data, None)


def file_id(book_id):
    """公開側のファイル名（書名や id が分からない短い印。鍵から作るので、合言葉を知らないと対応が分からない）"""
    return hmac.new(site_key(), b"file:" + book_id.encode(), hashlib.sha256).hexdigest()[:16]


b64 = lambda b: base64.b64encode(b).decode()


# ---------- 本の一覧（元データの books.json） ----------
def load_books():
    f = DATA / "books.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_books(books):
    (DATA / "books.json").write_text(json.dumps(books, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pages_of(book_id):
    d = DATA / "pages" / book_id
    return sorted(d.glob("*.jpg")) if d.exists() else []


# ---------- 写真 → ページ ----------
def shot_time(path):
    """撮った時刻（EXIF）。なければ None"""
    from PIL import Image
    try:
        ex = Image.open(path).getexif()
        t = ex.get_ifd(0x8769).get(0x9003) or ex.get(0x0132)
        return str(t) if t else None
    except Exception:
        return None


def add(book_id, files, title=None, author=None, gray=None):
    from PIL import Image, ImageOps
    try:
        import pillow_heif; pillow_heif.register_heif_opener()  # iPhone の HEIC も読めるように（入っていれば）
    except ImportError:
        pass
    if not re.fullmatch(r"[a-z0-9][a-z0-9\-]*", book_id):
        die("本の id は半角の英小文字・数字・ハイフンで（例: linear-algebra）")
    books = load_books()
    b = next((x for x in books if x["id"] == book_id), None)
    if b is None:
        if not title:
            die(f"新しい本です。--title で書名を付けてください")
        b = {"id": book_id, "title": title, "author": author or "", "added": datetime.date.today().isoformat(), "gray": bool(gray)}
        books.append(b)
    else:
        if title: b["title"] = title
        if author is not None: b["author"] = author
        if gray is not None: b["gray"] = gray
    # 並び：全部に撮った時刻があればその順（撮った順＝ページ順）、なければファイル名の順
    files = [pathlib.Path(f) for f in files]
    times = [shot_time(f) for f in files]
    order = sorted(range(len(files)), key=(lambda i: (times[i], files[i].name)) if all(times) else (lambda i: files[i].name))
    out = DATA / "pages" / book_id
    out.mkdir(parents=True, exist_ok=True)
    n = len(pages_of(book_id))
    for i in order:
        im = ImageOps.exif_transpose(Image.open(files[i]))      # 写真の向きを直す
        im = im.convert("L" if b.get("gray") else "RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        n += 1
        dst = out / f"{n:04d}.jpg"
        im.save(dst, "JPEG", quality=JPEG_Q, optimize=True)     # EXIF（位置情報など）は付けない
        print(f"  p.{n:>3}  ← {files[i].name}" + (f"（{times[i]}）" if all(times) else ""))
    b["pages"] = n
    save_books(books)
    print(f"{b['title']}：{n} ページ")


# ---------- PDF（JPEG をそのまま埋め込む。作り直しても同じバイト列になるよう、日付は入れない） ----------
def make_pdf(title, author, jpgs):
    from PIL import Image
    objs = []                       # objs[i] = obj 番号 i+1 の中身（bytes）
    def new(body=b""):
        objs.append(body); return len(objs)
    cat, pages_n, info = new(), new(), new()
    kids = []
    for p in jpgs:
        data = p.read_bytes()
        with Image.open(p) as im:
            w, h, cs = im.width, im.height, ("DeviceGray" if im.mode == "L" else "DeviceRGB")
        H = round(A4_W * h / w, 2)
        img = new(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /%s /BitsPerComponent 8 /Filter /DCTDecode"
                  b" /Length %d >>\nstream\n" % (w, h, cs.encode(), len(data)) + data + b"\nendstream")
        cmd = b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (A4_W, H)
        cont = new(b"<< /Length %d >>\nstream\n" % len(cmd) + cmd + b"\nendstream")
        kids.append(new(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /XObject << /Im0 %d 0 R >> >>"
                        b" /Contents %d 0 R >>" % (pages_n, A4_W, H, img, cont)))
    u16 = lambda s: b"<FEFF" + s.encode("utf-16-be").hex().upper().encode() + b">"
    objs[cat - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_n
    objs[pages_n - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    objs[info - 1] = b"<< /Title %s /Author %s /Producer (Books) >>" % (u16(title), u16(author or ""))
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offs = []
    for i, body in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, cat, info, x)
    return bytes(out)


# ---------- サイト ----------
def build():
    have_data = (DATA / "site_key.txt").exists()
    LOCK.mkdir(exist_ok=True)
    if not have_data:
        # 元データがないセッション：前に作った暗号のままページだけ作る（中身は変わらない）
        enc = json.loads((LOCK / "catalog.json").read_text()) if (LOCK / "catalog.json").exists() else None
        print(f"注意: 元データ {DATA} がないので、前に作った暗号（lock/）のままページを作ります")
    else:
        cat, keep = [], {"catalog.json"}
        for b in load_books():
            jpgs = pages_of(b["id"])
            if not jpgs:
                print(f"注意: {b['id']} にページがありません（飛ばします）"); continue
            pdf = make_pdf(b["title"], b.get("author", ""), jpgs)
            iv, ct = encrypt(pdf)
            fid = file_id(b["id"])
            parts = [ct[i:i + CHUNK] for i in range(0, len(ct), CHUNK)]
            for n, part in enumerate(parts):
                f = LOCK / f"{fid}-{n}.bin"
                if not f.exists() or f.read_bytes() != part:
                    f.write_bytes(part)
                keep.add(f.name)
            cat.append({"id": b["id"], "title": b["title"], "author": b.get("author", ""), "added": b.get("added", ""),
                        "memo": b.get("memo", ""), "pages": len(jpgs), "size": len(pdf), "file": fid, "parts": len(parts),
                        "iv": b64(iv), "ver": hashlib.sha256(ct).hexdigest()[:10]})
            print(f"  {b['title']}：{len(jpgs)} ページ・{len(pdf) / 1e6:.1f} MB（{len(parts)} 個）")
        for f in LOCK.iterdir():               # もう使わない暗号は消す
            if f.name not in keep:
                f.unlink()
        iv, ct = encrypt(json.dumps(cat, ensure_ascii=False, sort_keys=True).encode())
        enc = {"v": 1, "salt": SALT, "iter": ITER, "iv": b64(iv), "ct": b64(ct)}
        (LOCK / "catalog.json").write_text(json.dumps(enc) + "\n")
        print(f"本 {len(cat)} 冊")
    page = PAGE.replace("__ENC__", json.dumps(enc) if enc else "null")
    ver = hashlib.sha256(page.encode()).hexdigest()[:12]
    (BASE / "index.html").write_text(page.replace("__APP_VERSION__", ver), encoding="utf-8")
    print("index.html を作りました")


PAGE = (BASE / "page.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "add":
        opt = {}
        rest = []
        it = iter(a[1:])
        for x in it:
            if x in ("--title", "--author"): opt[x[2:]] = next(it)
            elif x == "--gray": opt["gray"] = True
            elif x == "--color": opt["gray"] = False
            else: rest.append(x)
        if len(rest) < 2:
            die("python3 build.py add <本のid> <写真…> [--title 書名] [--author 著者] [--gray]")
        add(rest[0], rest[1:], opt.get("title"), opt.get("author"), opt.get("gray"))
    else:
        build()
