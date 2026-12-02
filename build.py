"""本棚（Books）：本のページの写真から PDF を作り、鍵付き（暗号）にして公開のサイトに載せる。

  python3 build.py add <本のid> <写真…> [--title 書名] [--author 著者] [--gray|--color] [--shot]
      写真をページとして足す（元データ側に保存）。--shot＝PDF ビューアなどのスクショから、ページだけを切り出す
      色のないページは自動で白黒にする（--gray＝全部白黒、--color＝全部カラー）。足したページの傾きも測る
  python3 build.py skew <本のid>
      本の全部のページの傾きを測り直す（0.2° 以上なら、PDF を作るときにまっすぐにする。画像は描き直さない）
  python3 build.py pdf <本のid> <出力.pdf>
      確かめ用に、本の PDF をこの端末に作る
  python3 build.py
      ページを暗号にし（1ページずつ）、本の一覧・ページの一覧と目次を暗号にして、index.html を作り直す

元データ（写真・本の一覧・合言葉）は private のリポジトリ Books に置く（このリポジトリの隣に clone。場所は環境変数 BOOKS_DATA でも変えられる）。
このリポジトリ（公開）には、暗号にしたもの（lock/）とページ（index.html）だけが入る。書名もファイル名も暗号の中にしか出ない。
"""
import base64, hashlib, hmac, html, json, os, pathlib, re, sys, unicodedata, datetime

BASE = pathlib.Path(__file__).parent
DATA = pathlib.Path(os.environ.get("BOOKS_DATA") or next((d for d in (BASE.parent / "Books", BASE.parent / "books") if d.exists()), BASE.parent / "Books"))
LOCK = BASE / "lock"
SALT, ITER = "books:site-key:v1", 600000  # 合言葉から鍵を作るとき（PBKDF2-SHA256）。変えると全端末で入れ直しになる
MAX_SIDE = 3000            # ページの写真の長い辺（px）。A4 で約 250dpi（小さい添字・細い線まで読める）
JPEG_Q = 92                # JPEG の画質。文字のまわりのにじみ（ブロックノイズ）が出ないくらい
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


def crop_shot(im):
    """スクショ（PDF ビューアなどの画面）から、まるごと見えているページだけを切り出す（上下のバーや隣のページの切れ端を除く）。
    画面の背景（左端の色）の行でページを区切り、いちばん高いまとまりをページとする。うまく取れないときは None"""
    import numpy as np
    g = np.asarray(im.convert("L")).astype(float)
    H, W = g.shape
    bg = float(np.median(g[:, 2:6]))
    col = np.median(g[H // 4: 3 * H // 4, :], axis=0)
    xs = np.where(np.abs(col - bg) > 6)[0]
    if len(xs) < W // 3 or xs.min() < 4 or xs.max() > W - 5:
        return None                                   # ページの左右の端が見えていない（拡大している）など
    x0, x1 = int(xs.min()), int(xs.max())
    # 行ごとに、ページの左右の縁のすぐ内側と、そのすぐ外（画面の背景）を比べる。外側の色も行ごとに取るので、
    # 画面のボタンの影などで暗くなっているところでも見分けられる。ページの縁は、背景より明るい（白い余白）か、ずっと暗い（灰色の帯など）。
    # 背景と同じか、少し暗いだけ（ページの影）なら、ページの外（ページとページの間など）
    def page_like(a, b, c, d):
        diff = np.median(g[:, a:b], axis=1) - np.median(g[:, c:d], axis=1)
        return (diff > 4) | (diff < -12)
    gap = ~(page_like(x0 + 2, x0 + 9, max(0, x0 - 8), x0 - 2) | page_like(x1 - 8, x1 - 1, x1 + 3, min(W, x1 + 9)))
    runs, y = [], 0
    while y < H:
        if gap[y]:
            y += 1; continue
        s = y
        while y < H and not gap[y]:
            y += 1
        runs.append((s, y))
    s, e = max(runs, key=lambda r: r[1] - r[0])
    if s == 0 or e == H:
        return None                                   # ページの上か下が画面からはみ出している
    return im.crop((x0, s, x1 + 1, e))


def measure_skew(im):
    """横書きの文字の行がまっすぐになる角度（度。画面で見て反時計回りが正）。2つの方法で測り、合うときだけ返す（合わなければ None）。
    (1) 行ごとの黒い点の数 P(y) の2乗の和が最大になる角度（黒い点の総数は回しても一定なので、行ごとの数のばらつきが最大になる角度）。
        ページの左半分と右半分で別々に探し、差が 0.15° 以内ならその平均
    (2) 左半分・右半分それぞれの、左端と右端の細い帯で、行の並び（行ごとの黒い点の数）がいちばん重なる上下のずれ s を探し、
        atan(s / 帯の間の距離)
    (1) の平均と、(2) のどちらかの値が 0.15° 以内で合えば (1) の平均。図ばかり・文字が少ない・段組みが複雑なページは None。
    縮めると細い線が薄くなって測り方が狂うので、元の大きさのまま測る"""
    import math
    import numpy as np
    from PIL import Image
    g = im.convert("L")
    W, H = g.size
    halves = ((int(W * .06), int(W * .49)), (int(W * .51), int(W * .94)))
    def profile_angle(xa, xb):
        bw = g.crop((xa, int(H * .1), xb, int(H * .9))).point(lambda v: 255 if v < 140 else 0)
        if np.asarray(bw).mean() < 255 * 0.01:          # 黒がほとんどない（白紙など）
            return None
        def score(t):
            p = np.asarray(bw.rotate(t, resample=Image.BICUBIC, fillcolor=0)).astype(np.float64).sum(axis=1)
            return float((p ** 2).sum())
        best = max(np.arange(-3, 3.01, 0.1), key=score)
        return float(max(np.arange(best - 0.1, best + 0.101, 0.01), key=score))
    blk = (np.asarray(g, dtype=np.float64) < 140).astype(np.float64)
    def shift_angle(xa, xb, w=110):
        y0, y1, m = int(H * .08), int(H * .92), 25
        A = blk[y0:y1, xa:xa + w].sum(axis=1); A = A - A.mean()
        sc = {}
        for s in range(-m, m + 1):
            B = blk[y0 + s:y1 + s, xb - w:xb].sum(axis=1); B = B - B.mean()
            sc[s] = float((A * B).sum() / (math.sqrt((A * A).sum() * (B * B).sum()) + 1e-9))
        s = max(sc, key=sc.get)
        if sc[s] < 0.3 or abs(s) == m:                   # 行の並びがよく重ならない
            return None
        l, c, r = sc[s - 1], sc[s], sc[s + 1]           # 山の頂点を放物線で細かく
        d = (l - r) / (2 * (l - 2 * c + r)) if l - 2 * c + r else 0.0
        # 右の帯で行が s だけ下（y が大きい）にある＝右下がりに傾いている → 反時計回り（正）に回すとまっすぐ
        return math.degrees(math.atan((s + d) / ((xb - w / 2) - (xa + w / 2))))
    a, b = (profile_angle(*h) for h in halves)
    if a is None or b is None or abs(a - b) > 0.15:
        return None
    p = (a + b) / 2
    if not any(s is not None and abs(s - p) <= 0.15 for s in (shift_angle(*h) for h in halves)):
        return None
    return round(p, 2)


SKEW_MIN = 0.2   # これより小さい傾きは直さない（測る誤差くらい）


def skew(book_id, quiet=False, only=None):
    """本のページの傾きを測り、SKEW_MIN 以上なら books.json の rotate（ページ番号 → 角度）に入れる。
    PDF を作るときに、画像は描き直さず「この角度で描く」と指定してまっすぐにする（画質は落ちない）"""
    from PIL import Image
    books = load_books()
    b = next((x for x in books if x["id"] == book_id), None)
    if b is None:
        die(f"本 {book_id} がありません")
    rot = b.setdefault("rotate", {})
    for p in pages_of(book_id):
        n = str(int(p.stem))
        if only is not None and int(n) not in only:
            continue
        with Image.open(p) as im:
            a = measure_skew(im)
        if a is not None and abs(a) >= SKEW_MIN:
            rot[n] = a
            msg = f"傾き {a:+.2f}° → まっすぐにする"
        else:
            rot.pop(n, None)
            msg = "測れない（図が多い・文字が少ない）" if a is None else f"傾き {a:+.2f}°（直さない）"
        if not quiet or n in rot:
            print(f"  p.{int(n):>3}  {msg}")
    if not rot:
        b.pop("rotate")
    else:
        b["rotate"] = dict(sorted(rot.items(), key=lambda kv: int(kv[0])))
    save_books(books)


def is_gray(im):
    """色のない（白黒の）ページか"""
    import numpy as np
    a = np.asarray(im.convert("RGB").reduce(4)).astype(int)
    return int(np.abs(a - a.mean(axis=2, keepdims=True)).max()) <= 12


def add(book_id, files, title=None, author=None, gray=None, shot=False):
    """写真をページとして足す。gray：True＝白黒、False＝カラー、None（ふつう）＝ページごとに色がなければ白黒。
    shot：スクショから、まるごと見えているページだけを切り出す"""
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
        b = {"id": book_id, "title": title, "author": author or "", "added": datetime.date.today().isoformat()}
        books.append(b)
    else:
        if title: b["title"] = title
        if author is not None: b["author"] = author
    if gray is not None:
        b["gray"] = gray
    # 並び：全部に撮った時刻があればその順（撮った順＝ページ順）、なければファイル名の順
    files = [pathlib.Path(f) for f in files]
    times = [shot_time(f) for f in files]
    order = sorted(range(len(files)), key=(lambda i: (times[i], files[i].name)) if all(times) else (lambda i: files[i].name))
    ims = []
    for i in order:
        im = ImageOps.exif_transpose(Image.open(files[i]))      # 写真の向きを直す
        if shot:
            c = crop_shot(im)
            if c is None:
                die(f"{files[i].name} からページを切り出せませんでした（ページ全体が画面に入るように撮ってください）。何も足していません")
            im = c
        ims.append((i, im))
    if shot:
        # 1冊のページの縦横比はふつう同じ。すでにあるページ（なければ今回のページの真ん中の値）と 1.5% 以上違えば、切り出しの誤りとみて何も足さない
        have = pages_of(book_id)
        if have:
            with Image.open(have[0]) as p0:
                ref = p0.height / p0.width
        else:
            rs = sorted(im.height / im.width for _, im in ims)
            ref = rs[len(rs) // 2]
        bad = [f"{files[i].name}（{im.width}×{im.height}）" for i, im in ims if abs(im.height / im.width - ref) > ref * 0.015]
        if bad:
            die("ページの縦横比が他のページと違います（切り出しの誤りかも）。何も足していません: " + "、".join(bad))
    out = DATA / "pages" / book_id
    out.mkdir(parents=True, exist_ok=True)
    n = len(pages_of(book_id))
    for i, im in ims:
        g = b.get("gray")
        im = im.convert("L" if g or (g is None and is_gray(im)) else "RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        n += 1
        dst = out / f"{n:04d}.jpg"
        im.save(dst, "JPEG", quality=JPEG_Q, optimize=True, subsampling=0)     # 色も間引かない（赤字などがにじまない）。EXIF（位置情報など）は付けない
        print(f"  p.{n:>3}  ← {files[i].name}（{im.width}×{im.height}・{'白黒' if im.mode == 'L' else 'カラー'}）"
              + (f"　{times[i]}" if all(times) else ""))
    b["pages"] = n
    save_books(books)
    print(f"{b['title']}：{n} ページ")
    skew(book_id, quiet=True, only=range(n - len(ims) + 1, n + 1))   # 足したページの傾きを測る（直すものだけ出す）


# ---------- PDF（JPEG をそのまま埋め込む。作り直しても同じバイト列になるよう、日付は入れない） ----------
def make_pdf(title, author, jpgs, rotate=None):
    """rotate：ページ番号（1 から。文字列）→ まっすぐにする角度（度。反時計回りが正）。ページの真ん中を中心に回して描く"""
    import math
    from PIL import Image
    rotate = rotate or {}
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
        rot = b""
        a = rotate.get(str(int(p.stem)))
        if a:
            # ページの真ん中 (cx, cy) を中心に a 度回す：p' = R(p − c) + c。PDF の cm [cos sin −sin cos e f] で、
            # (e, f) = c − R c。PDF は y が上向きなので、正の角度は画面で見て反時計回り（PIL の rotate と同じ向き）
            t = math.radians(a)
            cx, cy = A4_W / 2, H / 2
            e, f = cx - (cx * math.cos(t) - cy * math.sin(t)), cy - (cx * math.sin(t) + cy * math.cos(t))
            rot = b"%.6f %.6f %.6f %.6f %.2f %.2f cm " % (math.cos(t), math.sin(t), -math.sin(t), math.cos(t), e, f)
        cmd = b"q " + rot + b"%.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (A4_W, H)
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
def page_id(book_id, data):
    """ページの暗号のファイル名（鍵とページの中身から作る16桁。中身が同じなら同じ名前＝足したページの分だけファイルが増える）"""
    return hmac.new(site_key(), b"page:" + book_id.encode() + b":" + hashlib.sha256(data).digest(), hashlib.sha256).hexdigest()[:16]


def encrypt_json(obj, **extra):
    iv, ct = encrypt(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode())
    return {"v": 2, **extra, "iv": b64(iv), "ct": b64(ct)}


def toc_ranges(toc, total):
    """目次の各項目のページの範囲 [(始め, 終わり)]。page のない項目（年代の見出しなど）は、すぐ下の項目のページから。
    終わりは、次の同じかそれより上の段の項目の手前（なければ本の最後 total）"""
    lv = [t.get("level", 0) for t in toc]
    start = [None] * len(toc)
    for i in range(len(toc) - 1, -1, -1):
        start[i] = toc[i].get("page") or (start[i + 1] if i + 1 < len(toc) else None)
        if start[i] is None:
            die(f"目次の「{toc[i]['title']}」のページが決まりません")
    out = []
    for i in range(len(toc)):
        j = next((j for j in range(i + 1, len(toc)) if lv[j] <= lv[i]), None)
        out.append((start[i], start[j] - 1 if j is not None else total))
    return out


def build():
    """lock/ の形（v2）：
    lock/catalog.json            本の一覧（書名・ページ数など。index.html にも埋め込む）
    lock/<本の印>/index.json      その本のページの一覧（ページごとのファイル名・大きさ・白黒・傾き）と目次
    lock/<本の印>/<ページの印>.bin  ページの JPEG を暗号にしたもの（先頭 12 バイトが初期化ベクトル）
    PDF はページで、選んだところ（目次の項目・全部）のページだけを読み込んで、その場で作る"""
    from PIL import Image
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
            fid = file_id(b["id"])
            (LOCK / fid).mkdir(exist_ok=True)
            pages, size, rot = [], 0, b.get("rotate") or {}
            for p in jpgs:
                data = p.read_bytes()
                pid = page_id(b["id"], data)
                f = LOCK / fid / f"{pid}.bin"
                if not f.exists():
                    iv, ct = encrypt(data)
                    f.write_bytes(iv + ct)
                keep.add(f"{fid}/{pid}.bin")
                with Image.open(p) as im:
                    e = {"n": int(p.stem), "f": pid, "w": im.width, "h": im.height}
                    if im.mode == "L":
                        e["g"] = 1
                if rot.get(str(e["n"])):
                    e["r"] = rot[str(e["n"])]
                pages.append(e)
                size += len(data)
            if [e["n"] for e in pages] != list(range(1, len(pages) + 1)):
                die(f"{b['id']} のページの番号が 1 から続いていません")
            toc, total = b.get("toc", []), max(b.get("total", 0), len(pages))
            idx = {"pages": pages, "toc": [dict(t, start=s, end=e) for t, (s, e) in zip(toc, toc_ranges(toc, total))]}
            ienc = encrypt_json(idx)
            (LOCK / fid / "index.json").write_text(json.dumps(ienc) + "\n")
            keep.add(f"{fid}/index.json")
            cat.append({"id": b["id"], "title": b["title"], "author": b.get("author", ""), "added": b.get("added", ""),
                        "memo": b.get("memo", ""), "pages": len(pages), "total": total, "size": size, "file": fid,
                        "ver": hashlib.sha256(ienc["ct"].encode()).hexdigest()[:10]})
            print(f"  {b['title']}：{len(pages)} ページ・{size / 1e6:.1f} MB・目次 {len(toc)} 項目")
        for f in sorted(LOCK.rglob("*"), reverse=True):   # もう使わない暗号は消す（中が空になった入れ物も）
            rel = f.relative_to(LOCK).as_posix()
            if f.is_file() and rel not in keep:
                f.unlink()
            elif f.is_dir() and not any(f.iterdir()):
                f.rmdir()
        enc = encrypt_json(cat, salt=SALT, iter=ITER)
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
            elif x == "--shot": opt["shot"] = True
            else: rest.append(x)
        if len(rest) < 2:
            die("python3 build.py add <本のid> <写真…> [--title 書名] [--author 著者] [--gray|--color] [--shot]")
        add(rest[0], rest[1:], opt.get("title"), opt.get("author"), opt.get("gray"), opt.get("shot", False))
    elif a and a[0] == "pdf":
        # 確かめ用：本の PDF をこの端末に作る（サイトで作るものと同じページ・傾き。目次のしおりは付かない）
        if len(a) != 3:
            die("python3 build.py pdf <本のid> <出力.pdf>")
        bk = next((x for x in load_books() if x["id"] == a[1]), None) or die(f"本 {a[1]} がありません")
        pathlib.Path(a[2]).write_bytes(make_pdf(bk["title"], bk.get("author", ""), pages_of(a[1]), bk.get("rotate")))
    elif a and a[0] == "skew":
        if len(a) != 2:
            die("python3 build.py skew <本のid>")
        skew(a[1])
    else:
        build()
