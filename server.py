#!/usr/bin/env python3
"""Corkboard local server: run the corkboard on your own computer without Supabase.

The live site runs on GitHub Pages + Supabase (see README.md). This server is for
trying it out or testing locally:

- Serves index.html and config.js at http://localhost:8787
- Keeps any number of boards in data/boards/ (one JSON file per board), with rolling
  backups in data/backups/ and deleted boards moved to data/trash/
- Stores photos and link thumbnails in data/uploads/
- Fetches link previews (title, description, thumbnail) for pasted URLs

No sign-in: it listens on 127.0.0.1 only. Uses the Python standard library.
Run:  python3 server.py            [--port 8787] [--data DIR] [--no-open]
"""
import argparse
import gzip
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
import webbrowser
import zlib
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urljoin, urlparse
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = UPLOADS = BOARDS = None
STATIC = {"/": "index.html", "/index.html": "index.html", "/config.js": "config.js",
          "/favicon-32.png": "favicon-32.png", "/favicon-192.png": "favicon-192.png",
          "/apple-touch-icon.png": "apple-touch-icon.png"}

BACKUP_EVERY = 15 * 60   # seconds between backup copies of a board
BACKUP_KEEP = 30         # backups kept per board

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# Many sites only hand their preview tags to link-unfurling bots.
BOT_UA = "facebookexternalhit/1.1 (compatible; Corkboard link preview)"

IMG_EXT = {
    "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
    "image/svg+xml": "svg", "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico",
    "image/avif": "avif", "image/bmp": "bmp",
}
EXT_TYPE = {v: k for k, v in IMG_EXT.items()}
EXT_TYPE["ico"] = "image/x-icon"

ID_RE = re.compile(r"^[a-z0-9]{8,32}$")
lock = threading.RLock()


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


# ---------- setup ----------

def configure(data_dir=None):
    global DATA, UPLOADS, BOARDS
    DATA = os.path.abspath(data_dir or os.path.join(ROOT, "data"))
    UPLOADS = os.path.join(DATA, "uploads")
    BOARDS = os.path.join(DATA, "boards")
    for d in (UPLOADS, BOARDS, os.path.join(DATA, "backups"), os.path.join(DATA, "trash")):
        os.makedirs(d, exist_ok=True)
    migrate_single_board()


def write_json(path, obj):
    tmp = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def migrate_single_board():
    """The first version kept one board in data/board.json. Copy it in as the first
    board, once. The old file is left where it was."""
    old, marker = os.path.join(DATA, "board.json"), os.path.join(DATA, ".migrated-v2")
    if not os.path.exists(old) or os.path.exists(marker):
        return
    try:
        doc = read_json(old)
    except Exception:
        return
    if not isinstance(doc, dict):
        return
    bid, mt = new_id(), os.path.getmtime(old)
    board = clean_board(doc)
    board.update(id=bid, title="Example board" if doc.get("sample") else "My first board",
                 created=mt, updated=mt, rev=1)
    write_json(board_path(bid), board)
    with open(marker, "w") as f:
        f.write(bid)


# ---------- boards ----------

def new_id():
    return uuid.uuid4().hex[:12]


def board_path(bid):
    if not ID_RE.match(bid or ""):
        raise NotFound()
    return os.path.join(BOARDS, bid + ".json")


def clean_board(doc):
    """Keep only the fields a board is made of."""
    out = {
        "items": doc.get("items") if isinstance(doc.get("items"), list) else [],
        "strings": doc.get("strings") if isinstance(doc.get("strings"), list) else [],
        "view": doc.get("view") if isinstance(doc.get("view"), dict) else None,
        "z": doc.get("z") if isinstance(doc.get("z"), (int, float)) else 1,
    }
    if isinstance(doc.get("shows"), list):   # presentations: ordered camera stops
        out["shows"] = doc["shows"][:50]
    for k in ("lastColor", "lastYarn"):
        if isinstance(doc.get(k), str):
            out[k] = doc[k][:20]
    return out


def clean_title(t):
    t = re.sub(r"\s+", " ", str(t or "")).strip()[:120]
    return t or "Untitled board"


_summaries = {}


def summary(path):
    """Title, times and a small sketch of a board, for the board list."""
    st = os.stat(path)
    hit = _summaries.get(path)
    if hit and hit[0] == (st.st_mtime_ns, st.st_size):
        return hit[1]
    doc = read_json(path)
    items = [i for i in doc.get("items", []) if isinstance(i, dict)]
    index, sketch = {}, []
    for i in items[:250]:
        try:
            sketch.append([round(i["x"]), round(i["y"]), round(i["w"]), round(i["h"]),
                           i.get("color", "yellow") if i.get("type") == "note" else i.get("type", "note")])
            index[i.get("id")] = len(sketch) - 1
        except (KeyError, TypeError, ValueError):
            pass
    lines = [[index[s["a"]], index[s["b"]]] for s in doc.get("strings", [])
             if isinstance(s, dict) and s.get("a") in index and s.get("b") in index][:250]
    out = {"id": doc.get("id"), "title": doc.get("title") or "Untitled board",
           "created": doc.get("created", 0), "updated": doc.get("updated", 0),
           "count": len(items), "sketch": sketch, "lines": lines}
    _summaries[path] = ((st.st_mtime_ns, st.st_size), out)
    return out


def list_boards():
    out = []
    for name in os.listdir(BOARDS):
        if name.endswith(".json") and ID_RE.match(name[:-5]):
            try:
                out.append(summary(os.path.join(BOARDS, name)))
            except Exception:
                pass
    out.sort(key=lambda b: -(b["updated"] or 0))
    return out


def create_board(title):
    with lock:
        bid, now = new_id(), time.time()
        board = clean_board({})
        board.update(id=bid, title=clean_title(title), created=now, updated=now, rev=1)
        write_json(board_path(bid), board)
        return summary(board_path(bid))


def get_board(bid):
    path = board_path(bid)
    if not os.path.exists(path):
        raise NotFound()
    return read_json(path)


def save_board(bid, raw):
    """Save a board. Each save names the revision it was based on; a save from a stale
    tab (based on an older revision) is refused so it can't overwrite newer work."""
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise ValueError("board must be a JSON object")
    with lock:
        path = board_path(bid)
        if not os.path.exists(path):
            raise NotFound()
        cur = read_json(path)
        rev = int(cur.get("rev") or 0)
        base = doc.get("base")
        if base is not None and int(base) != rev:
            raise Conflict(rev)
        board = clean_board(doc)
        board.update(id=bid, title=cur.get("title") or "Untitled board",
                     created=cur.get("created", time.time()), updated=time.time(), rev=rev + 1)
        backup_board(bid, path)
        write_json(path, board)
        return {"rev": rev + 1, "updated": board["updated"]}


def rename_board(bid, title):
    with lock:
        path = board_path(bid)
        if not os.path.exists(path):
            raise NotFound()
        cur = read_json(path)
        cur["title"] = clean_title(title)
        write_json(path, cur)
        return summary(path)


def delete_board(bid):
    with lock:
        path = board_path(bid)
        if not os.path.exists(path):
            raise NotFound()
        shutil.move(path, os.path.join(DATA, "trash", f"{bid}-{time.strftime('%Y%m%d-%H%M%S')}.json"))


def backup_board(bid, path):
    d = os.path.join(DATA, "backups")
    mine = sorted(n for n in os.listdir(d) if n.startswith(bid + "-"))
    if mine and time.time() - os.path.getmtime(os.path.join(d, mine[-1])) < BACKUP_EVERY:
        return
    shutil.copy2(path, os.path.join(d, f"{bid}-{time.strftime('%Y%m%d-%H%M%S')}.json"))
    for old in mine[:max(0, len(mine) + 1 - BACKUP_KEEP)]:
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass


# ---------- images ----------

def sniff(b):
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:4] == b"GIF8":
        return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    if b[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    if b[:2] == b"BM":
        return "image/bmp"
    head = b[:1024].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in b[:4096].lower()):
        return "image/svg+xml"
    return None


def save_image(data, ctype=None):
    t = sniff(data) or (ctype or "").split(";")[0].strip().lower()
    ext = IMG_EXT.get(t)
    if not ext or not data:
        raise ValueError("not an image")
    name = f"{uuid.uuid4().hex[:16]}.{ext}"
    with open(os.path.join(UPLOADS, name), "wb") as f:
        f.write(data)
    return "/uploads/" + name


def fetch(url, ua=BROWSER_UA, accept="*/*", limit=3_000_000, referer=None, timeout=10):
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("only http(s) links can be previewed")
    headers = {"User-Agent": ua, "Accept": accept, "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
    with urlopen(Request(url, headers=headers), timeout=timeout) as r:
        data = r.read(limit + 1)
        enc = (r.headers.get("Content-Encoding") or "").lower()
        if enc in ("gzip", "x-gzip"):
            data = gzip.decompress(data)
        elif enc == "deflate":
            data = zlib.decompress(data, -zlib.MAX_WBITS)
        return r.geturl(), r.headers.get("Content-Type", ""), data


def download_image(url, referer=None, limit=15_000_000):
    _, ctype, data = fetch(url, accept="image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
                           limit=limit, referer=referer)
    if len(data) > limit:
        raise ValueError("image is too large")
    return save_image(data, ctype)


# ---------- link previews ----------

class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.icons, self.title, self._in_title = {}, [], "", False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").strip().lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"]
        elif tag == "title":
            self._in_title = True
        elif tag == "link" and a.get("href") and "icon" in a.get("rel", "").lower():
            self.icons.append((a.get("rel", "").lower(), a.get("sizes", ""), a["href"]))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, d):
        if self._in_title and len(self.title) < 400:
            self.title += d

    def get(self, *keys):
        for k in keys:
            v = self.meta.get(k)
            if v and v.strip():
                return v.strip()
        return ""

    def best_icon(self):
        def size(s):
            m = re.match(r"(\d+)", s or "")
            return int(m.group(1)) if m else 16
        if not self.icons:
            return ""
        apple = [i for i in self.icons if "apple-touch-icon" in i[0]]
        return max(apple or self.icons, key=lambda i: size(i[1]))[2]


def decode(data, ctype):
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I)
    enc = m.group(1) if m else None
    if not enc:
        m2 = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:4096], re.I)
        enc = m2.group(1).decode("ascii", "ignore") if m2 else "utf-8"
    try:
        return data.decode(enc, "replace")
    except LookupError:
        return data.decode("utf-8", "replace")


def clean(s, n):
    return re.sub(r"\s+", " ", s or "").strip()[:n]


# Titles of bot checks and error pages some sites send instead of the article.
BLOCK_PAGE = re.compile(r"^(just a moment|attention required|access denied|are you a robot|verifying you are human|"
                        r"security check|captcha|403 forbidden|404 not found|page not found)\b", re.I)
YOUTUBE = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})")


def preview(url):
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    host = re.sub(r"^www\.", "", urlparse(url).hostname or "")
    out = {"url": url, "title": "", "desc": "", "site": host, "img": "", "icon": ""}

    yt = YOUTUBE.search(url)
    if yt:
        vid = yt.group(1)
        try:
            _, _, d = fetch("https://www.youtube.com/oembed?format=json&url=" + quote(url, safe=""))
            j = json.loads(d)
            out["title"], out["desc"] = clean(j.get("title"), 300), clean(j.get("author_name"), 200)
        except Exception:
            pass
        for q in ("maxresdefault", "hqdefault"):
            try:
                out["img"] = download_image(f"https://i.ytimg.com/vi/{vid}/{q}.jpg")
                break
            except Exception:
                pass
        out["site"] = "YouTube"
        return out

    best, best_score = None, -1
    for ua in (BROWSER_UA, BOT_UA):
        try:
            final, ctype, data = fetch(url, ua=ua, accept="text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8")
        except Exception as e:
            out["error"] = str(e)[:200]
            continue
        ct = ctype.split(";")[0].strip().lower()
        if ct.startswith("image/") or sniff(data[:4096]):
            try:
                out["img"] = save_image(data[:15_000_000], ct)
                out["title"] = os.path.basename(urlparse(final).path) or host
                out.pop("error", None)
            except Exception:
                pass
            return out
        p = MetaParser()
        try:
            p.feed(decode(data[:3_000_000], ctype))
        except Exception:
            pass
        has_img = bool(p.get("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src", "image"))
        score = has_img * 2 + bool(p.get("og:title", "twitter:title"))
        if score > best_score:
            best, best_score = (final, p), score
        if score == 3:
            break

    if not best:
        return out
    final, p = best
    out.pop("error", None)
    out["title"] = clean(p.get("og:title", "twitter:title") or p.title, 300)
    if BLOCK_PAGE.match(out["title"]):
        out["title"] = ""  # a bot check or error page, not the real page
        return out
    out["desc"] = clean(p.get("og:description", "twitter:description", "description"), 400)
    site = p.get("og:site_name")
    if site:
        out["site"] = clean(site, 80)
    img = p.get("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src", "image", "thumbnailurl")
    if img:
        try:
            out["img"] = download_image(urljoin(final, img), referer=final)
        except Exception:
            pass
    icon = p.best_icon() or "/favicon.ico"
    try:
        out["icon"] = download_image(urljoin(final, icon), referer=final, limit=1_000_000)
    except Exception:
        pass
    return out


# ---------- HTTP ----------

BOARD_ROUTE = re.compile(r"^/api/boards/([^/]+)(/rename)?$")


class Handler(BaseHTTPRequestHandler):
    server_version = "Corkboard/2.0"

    def log_message(self, *args):
        pass

    def hosts(self):
        port = self.server.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def host_ok(self):
        return (self.headers.get("Host") or "").lower() in self.hosts()

    def api_ok(self):
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in {"http://" + h for h in self.hosts()}:
            return False
        return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

    def send(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200):
        self.send(code, json.dumps(obj).encode(), "application/json", {"Cache-Control": "no-store"})

    def body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n)

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, b"Forbidden", "text/plain")
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in STATIC:
            name = STATIC[u.path]
            try:
                with open(os.path.join(ROOT, name), "rb") as f:
                    ctype = ("text/html; charset=utf-8" if name.endswith(".html") else
                             "image/png" if name.endswith(".png") else "text/javascript; charset=utf-8")
                    return self.send(200, f.read(), ctype, {"Cache-Control": "no-cache"})
            except OSError:
                return self.send(404, b"Not found", "text/plain")
        if u.path.startswith("/uploads/"):
            name = u.path[len("/uploads/"):]
            ext = name.rsplit(".", 1)[-1].lower()
            path = os.path.join(UPLOADS, name)
            if not re.fullmatch(r"[\w-]+\.\w+", name) or not os.path.isfile(path):
                return self.send(404, b"Not found", "text/plain")
            with open(path, "rb") as f:
                return self.send(200, f.read(), EXT_TYPE.get(ext, "application/octet-stream"), {
                    "Cache-Control": "public, max-age=31536000, immutable",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                })
        if not u.path.startswith("/api/"):
            return self.send(404, b"Not found", "text/plain")
        if not self.api_ok():
            return self.json({"error": "forbidden"}, 403)
        try:
            if u.path == "/api/ping":
                return self.json({"app": "corkboard", "version": 2})
            if u.path == "/api/board":
                # The single-board route of the first version: tell any old open tab to reload.
                return self.json({"error": "moved"}, 409)
            if u.path == "/api/boards":
                return self.json({"boards": list_boards()})
            m = BOARD_ROUTE.match(u.path)
            if m and not m.group(2):
                return self.json(get_board(m.group(1)))
            if u.path == "/api/preview":
                return self.json(preview(q.get("url", [""])[0]))
            if u.path == "/api/image":
                return self.json({"url": download_image(q.get("url", [""])[0])})
        except NotFound:
            return self.json({"error": "not found"}, 404)
        except Exception as e:
            return self.json({"error": str(e)[:200]}, 400)
        return self.json({"error": "not found"}, 404)

    def do_HEAD(self):
        self.do_GET()

    def do_PUT(self):
        self.do_POST()

    def do_DELETE(self):
        if not self.host_ok() or not self.api_ok():
            return self.json({"error": "forbidden"}, 403)
        m = BOARD_ROUTE.match(urlparse(self.path).path)
        if not m or m.group(2):
            return self.json({"error": "not found"}, 404)
        try:
            delete_board(m.group(1))
            return self.json({"ok": True})
        except NotFound:
            return self.json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.host_ok() or not self.api_ok():
            return self.json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path
        try:
            if path == "/api/board":
                return self.json({"error": "moved"}, 409)
            if path == "/api/boards":
                return self.json(create_board(json.loads(self.body(20_000) or b"{}").get("title")))
            m = BOARD_ROUTE.match(path)
            if m and m.group(2):
                return self.json(rename_board(m.group(1), json.loads(self.body(20_000) or b"{}").get("title")))
            if m:
                return self.json(save_board(m.group(1), self.body(200_000_000)))
            if path == "/api/upload":
                return self.json({"url": save_image(self.body(60_000_000), self.headers.get("Content-Type"))})
        except Conflict as c:
            return self.json({"error": "conflict", "rev": c.args[0]}, 409)
        except NotFound:
            return self.json({"error": "not found"}, 404)
        except Exception as e:
            return self.json({"error": str(e)[:200]}, 400)
        return self.json({"error": "not found"}, 404)


def already_running(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.6) as r:
            return json.loads(r.read()).get("app") == "corkboard"
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description="Run the corkboard locally.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CORKBOARD_PORT", "8787")))
    ap.add_argument("--data", help="folder for boards and photos (default: data/ next to this file)")
    ap.add_argument("--no-open", action="store_true", help="don't open the browser")
    args = ap.parse_args()
    configure(args.data)

    server = None
    for port in range(args.port, args.port + 20):
        if already_running(port):
            url = f"http://localhost:{port}/"
            print(f"Corkboard is already running at {url}")
            if not args.no_open:
                webbrowser.open(url)
            return
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if not server:
        sys.exit("No free port between %d and %d." % (args.port, args.port + 19))
    url = f"http://localhost:{server.server_address[1]}/"
    print(f"\n  Corkboard is running at {url}\n  Boards and photos are saved in {DATA}\n"
          "  Keep this window open while you use it. Press Ctrl+C to stop.\n")
    if not args.no_open:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
