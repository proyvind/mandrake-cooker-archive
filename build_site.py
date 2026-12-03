"""Render a static, searchable mailing-list archive from the public mbox only."""
import argparse
import base64
import collections
import datetime as dt
from email.header import decode_header
from email.parser import BytesParser
from email.utils import parseaddr
import gzip
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import unicodedata

from export_cooker import date_value, head, identities, mbox_records, opted_out

SITE = "https://proyvind.github.io/mandrake-cooker-archive/"
RELEASE = "https://github.com/proyvind/mandrake-cooker-archive/releases/tag/2026-12-03"
MONTH_SIZE = 240
META_SIZE = 256
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
REFS = re.compile(r"<[^<>\s]+>")
SOURCE = Path(__file__).resolve().parent
e = html.escape


def text_header(value):
    if value is None:
        return ""
    try:
        chunks = decode_header(str(value))
    except (ValueError, LookupError):
        chunks = [(str(value), None)]
    text = "".join(decode(value, charset) if isinstance(value, bytes) else value for value, charset in chunks)
    return " ".join(text.replace("\x00", "").split())


def decode(data, charset):
    for encoding in (charset, "utf-8", "windows-1252"):
        if encoding:
            try:
                return data.decode(encoding)
            except (LookupError, UnicodeError, TypeError):
                pass
    return data.decode("utf-8", "replace")


class ReadHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "blockquote", "hr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("p", "div", "li", "tr"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def visible(part, files):
    name = text_header(part.get_filename())
    kind = part.get_content_type()
    if part.get_content_disposition() == "attachment" or (name and kind not in ("text/plain", "text/html")):
        files.append(name or kind)
        return ""
    if part.is_multipart():
        children = part.get_payload()
        if kind == "multipart/alternative":
            children = sorted(children, key=lambda c: c.get_content_type() != "text/plain")
            for child in children:
                value = visible(child, files)
                if value.strip():
                    return value
            return ""
        return "\n".join(visible(child, files) for child in children)
    if kind not in ("text/plain", "text/html"):
        files.append(name or kind)
        return ""
    data = part.get_payload(decode=True)
    if data is None:
        body = str(part.get_payload() or "")
    else:
        body = decode(data, part.get_content_charset())
    body = body.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    if kind == "text/html":
        parser = ReadHTML()
        try:
            parser.feed(body)
            parser.close()
            body = "".join(parser.parts)
        except (ValueError, AssertionError):
            body = re.sub(r"<[^>]*>", "", body)
    return body.rstrip()


def read_public(path):
    with gzip.open(path, "rb") as f:
        for raw in mbox_records(f):
            h = head(raw)
            if opted_out(h):
                raise ValueError("Archive opt-out in public mailbox")
            yield h, raw


def shell(title, body, base="", canonical="", script=False):
    head_tag = f'<link rel="canonical" href="{SITE}{e(canonical)}">' if canonical else ""
    js = f'<script src="{base}search.js" defer></script>' if script else ""
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{e(title)}</title><link rel="stylesheet" href="{base}archive.css">{head_tag}{js}'
            f'<main><nav><a href="{base}index.html">Mandrake Cooker</a> · <a href="{base}search.html">Search</a></nav>'
            f'{body}</main></html>')


def slug(key):
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def url(token):
    return f"m/{token[:2]}/{token}.html"


def month_file(month, page=0):
    return f"months/{month}{'-'+str(page+1) if page else ''}.html"


def add_posting(postings, token, doc):
    last, encoded = postings.get(token, (0, None))
    if encoded is None:
        encoded = bytearray()
    n = doc - last
    while n >= 128:
        encoded.append(n % 128 + 128)
        n //= 128
    encoded.append(n)
    postings[token] = (doc, encoded)


def bucket(token):
    h = 2166136261
    for c in token.encode():
        h = ((h ^ c) * 16777619) & 0xffffffff
    return h % 512


def gzip_json(path, data):
    with gzip.GzipFile(str(path), "wb", compresslevel=5, mtime=0) as out:
        out.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def save_sitemaps(out, links):
    sitemaps = []
    for start in range(0, len(links), 30000):
        name = f"maps/pages-{start//30000+1}.xml"
        sitemaps.append(name)
        content = "".join(f"<url><loc>{SITE}{link}</loc></url>\n" for link in links[start:start+30000])
        (out/name).write_text('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'+content+'</urlset>')
    items = "".join(f"<sitemap><loc>{SITE}{name}</loc></sitemap>\n" for name in sitemaps)
    (out/"sitemap.xml").write_text('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'+items+'</sitemapindex>')


def build(mailbox, report, out):
    out.mkdir(parents=True, exist_ok=True)
    for directory in ("idx", "months", "m", "maps"):
        (out/directory).mkdir(exist_ok=True)
    for name in ("archive.css", "search.js"):
        shutil.copyfile(SOURCE/"web"/name, out/name)
    info = json.loads(report.read_text())
    with mailbox.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != info["public_mbox_sha256"]:
            raise ValueError("Public mailbox checksum mismatch")
    shutil.copyfile(report, out/"coverage.json")
    rows, refs, doc_by_id = [], [], {}
    months = collections.defaultdict(list)
    tokens = set()
    for i, (h, raw) in enumerate(read_public(mailbox)):
        keys = identities(h, raw, None)
        token = slug(keys[0])
        if token in tokens:
            raise ValueError("Duplicate message URL")
        tokens.add(token)
        name, address = parseaddr(text_header(h.get("from")), strict=False)
        author = name or address or text_header(h.get("from")) or "Unknown sender"
        subject = text_header(h.get("subject")) or "(no subject)"
        date = date_value(h)
        date_string = date.strftime("%Y-%m-%d %H:%M") if date else ""
        month = date.strftime("%Y-%m") if date else "unknown"
        rows.append((token, date_string, subject, author))
        months[month].append(i)
        for key in keys:
            doc_by_id[key] = i
        ids = REFS.findall(str(h.get("References") or "")) + REFS.findall(str(h.get("In-Reply-To") or ""))
        refs.append(ids)
    if len(rows) != info["public_mbox_unique_messages"]:
        raise ValueError("Mailbox size disagrees with coverage report")
    parents = []
    children = collections.defaultdict(list)
    for i, ref in enumerate(refs):
        parent = next((doc_by_id[k] for k in reversed(ref) if k in doc_by_id and doc_by_id[k] != i), None)
        parents.append(parent)
        if parent is not None:
            children[parent].append(i)
    del refs, doc_by_id, tokens
    print(f"Rendering {len(rows)} pages", flush=True)
    postings = {}
    links = ["index.html", "download.html"]
    directory_names = {r[0][:2] for r in rows}
    for name in directory_names:
        (out/"m"/name).mkdir(exist_ok=True)
    for i, (h, raw) in enumerate(read_public(mailbox)):
        token, date, title, author = rows[i]
        files = []
        body = visible(BytesParser().parsebytes(raw), files)
        searchable = " ".join([title, author, text_header(h.get("from")), text_header(h.get("Message-ID")), body] + files)
        for word in set(WORDS.findall(unicodedata.normalize("NFKC", searchable).lower())):
            if len(word) <= 80:
                add_posting(postings, word, i)
        month = date[:7] or "unknown"
        nav = '<a href="../../'+ month_file(month) +'">'+e(date + " UTC" if date else "Undated")+'</a>'
        body_html = '<h1>'+e(title)+'</h1><p>'+e(author)+' · '+nav+'</p>'
        p = parents[i]
        if p is not None:
            body_html += '<p>In reply to <a href="../../'+url(rows[p][0])+'">'+e(rows[p][2])+'</a></p>'
        body_html += '<pre>'+e(body, quote=False)+'</pre>'
        if files:
            body_html += '<p>Attachments in the <a href="../../download.html">original mailbox</a> · '+e(", ".join(files))+'</p>'
        if children[i]:
            body_html += '<h2>Replies</h2><ul>' + "".join('<li><a href="../../'+url(rows[c][0])+'">'+e(rows[c][2])+'</a> · '+e(rows[c][3])+'</li>' for c in children[i]) + '</ul>'
        link = url(token)
        (out/link).write_text(shell(title, body_html, "../../", link))
        links.append(link)
    grouped = [dict() for _ in range(512)]
    for word, (_, encoded) in postings.items():
        grouped[bucket(word)][word] = base64.b64encode(encoded).decode("ascii")
    del postings
    for i, group in enumerate(grouped):
        gzip_json(out/"idx"/f"t{i}.json.gz", group)
    for i in range(0,len(rows),META_SIZE):
        gzip_json(out/"idx"/f"d{i//META_SIZE}.json.gz", rows[i:i+META_SIZE])

    years = collections.defaultdict(list)
    for month, docs in sorted(months.items(), reverse=True):
        docs.sort(key=lambda i: (rows[i][1], i), reverse=True)
        years[month[:4] if month != "unknown" else "Undated"].append((month, len(docs)))
        for offset in range(0, len(docs), MONTH_SIZE):
            idx = offset//MONTH_SIZE
            items = []
            for doc in docs[offset:offset+MONTH_SIZE]:
                tok, date, subj, author = rows[doc]
                items.append('<li><a href="../'+url(tok)+'">'+e(subj)+'</a> · '+e(author)+' <small>'+e(date)+'</small></li>')
            next_page = '<a href="../'+month_file(month,idx+1)+'">Older posts</a>' if offset + MONTH_SIZE < len(docs) else ""
            prev = '<a href="../'+month_file(month,idx-1)+'">Newer posts</a>' if idx else ""
            controls = ' · '.join(x for x in (prev, next_page) if x)
            name = month_file(month,idx)
            body = f'<h1>{e(month)}</h1><p>{len(docs):,} messages · Page {idx+1}</p><p>{controls}</p><ul>' + "".join(items) + f'</ul><p>{controls}</p>'
            (out/name).write_text(shell("Cooker · "+month, body, "../", name))
            links.append(name)
    search_form = '<form action="search.html" role="search"><label for="q">Search messages</label><div><input id="q" name="q" type="search" required maxlength="256"><button>Search</button></div></form>'
    year_blocks = []
    for year, values in years.items():
        items = []
        for month, n in values:
            label = dt.date(int(month[:4]),int(month[-2:]),1).strftime("%B") if month != "unknown" else month
            items.append('<li><a href="'+month_file(month)+'">'+e(label)+'</a> <small>'+f'{n:,}'+'</small></li>')
        year_blocks.append('<section><h3>'+e(year)+'</h3><ul class="months">'+''.join(items)+'</ul></section>')
    progress = ""
    if info.get("status") == "partial_gmane_snapshot":
        progress = (f'<p><strong>Partial snapshot.</strong> {info["nntp_article_bodies_verified"]:,} of the '
                    f'{info["source_inventory_count"]:,} listed Gmane articles have been retrieved. '
                    f'{info["source_articles_still_needed"]:,} are still pending.</p>')
    home = (f'<h1>Mandrake Cooker mailing list</h1><p>The public development correspondence of Mandrake Linux and Mandriva. '
            f'This archive contains {len(rows):,} messages and includes the later Cooker list hosted by Zarb.</p>'+progress+search_form+
            '<p><a href="download.html">Download the original messages</a> · <a href="coverage.json">Coverage and checksums</a> · <a href="sitemap.xml">Sitemap</a></p>'
            '<h2>Browse by month</h2>'+''.join(year_blocks))
    (out/"index.html").write_text(shell("Mandrake Cooker mailing list archive", home, canonical="index.html"))
    (out/"search.html").write_text(shell("Search the Cooker archive", '<h1>Search the Cooker archive</h1>'+search_form+
        '<p>Search subjects, senders and message text. All words must match.</p><p id="status" aria-live="polite"></p><ol id="results"></ol><button id="more" hidden>Show more results</button>', script=True))
    asset_url = RELEASE.replace("/tag/", "/download/") + "/"
    size = mailbox.stat().st_size / (1024 * 1024)
    download = (f'<h1>Download the Cooker messages</h1>{progress}<p>{len(rows):,} messages with their original headers, MIME parts and attachments.</p>'
                f'<ul><li><a href="{asset_url}mandrake-cooker-public.mbox.gz">Complete public mailbox</a> · gzip, {size:,.1f} MiB</li>'
                f'<li><a href="{asset_url}SHA256SUMS">SHA-256 checksum</a></li><li><a href="coverage.json">Coverage by month and source</a></li></ul>')
    (out/"download.html").write_text(shell("Download the Cooker messages", download, canonical="download.html"))
    save_sitemaps(out, links)
    (out/"robots.txt").write_text("User-agent: *\nAllow: /\nSitemap: "+SITE+"sitemap.xml\n")
    print("Indexed", len(rows), "messages on", len(links), "crawlable pages.", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mbox",type=Path)
    ap.add_argument("coverage",type=Path)
    ap.add_argument("output",type=Path)
    args = ap.parse_args()
    build(args.mbox,args.coverage,args.output)
