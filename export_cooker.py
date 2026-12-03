"""Build verified public and private mboxrd files from a Cooker NNTP snapshot."""
import argparse
import collections
import contextlib
import datetime
import email.policy
import gzip
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import zlib
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCES = ROOT / "sources"
GROUP = "gmane.linux.mandrake.cooker.devel"
PUBLIC_FILENAME = "mandrake-cooker-public.mbox.gz"
HEADER = BytesHeaderParser(policy=email.policy.compat32)
ENVELOPE = re.compile(rb"^From \S+\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s")
FROM_LINE = re.compile(rb"^(>*From )", re.M)
UNQUOTE = re.compile(rb"^>(>*From )", re.M)
ID = re.compile(r"<[^<>\s]+>")
OPT_HEADERS = {"x-no-archive": {"yes", "true", "1"}, "archive": {"no"}, "x-archive": {"no", "never"}}
PRIMARY = "Gmane NNTP"
SUPPLEMENTS = {
    "Giganews 2014": (GROUP + ".20140218.mbox.gz", "478056f75492fce1ce0704c5b93085031514a17b"),
    "Usenet 2020": (GROUP + ".(587).mbox.7z", "1716c61ebbf40c6047c1b58398b419fa3cf60779"),
}

def digest(path, algorithm="sha256"):
    with path.open("rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest()

def head(raw):
    head_bytes = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0]
    return HEADER.parsebytes(head_bytes + b"\n\n")

def identities(h, raw, nntp_id):
    fields = [str(h.get("Message-ID") or ""), nntp_id or "", str(h.get("Original-Message-ID") or ""), str(h.get("X-Original-Message-ID") or "")]
    ids = list(dict.fromkeys(m.group() for field in fields for m in ID.finditer(field)))
    if not ids:
        ids.append("sha256:" + hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest())
    return ids

def opted_out(h):
    for name, values in OPT_HEADERS.items():
        for field in h.get_all(name, []):
            parts = re.split(r"[\s,;(]+", str(field).strip().lower())
            if values.intersection(parts):
                return True
    return False

def mbox_records(stream):
    record = None
    for line in stream:
        if ENVELOPE.match(line):
            if record is not None:
                yield UNQUOTE.sub(rb"\1", b"".join(record))
            record = []
        elif record is not None:
            record.append(line)
        elif line.strip():
            raise ValueError("Expected mbox From_ envelope")
    if record is not None:
        yield UNQUOTE.sub(rb"\1", b"".join(record))

def supplements():
    for name, (filename, checksum) in SUPPLEMENTS.items():
        path = SOURCES / filename
        if digest(path, "sha1") != checksum:
            raise ValueError("Source integrity failure: " + filename)
        if filename.endswith(".gz"):
            with gzip.open(path, "rb") as stream:
                for raw in mbox_records(stream):
                    yield name, None, None, raw
        else:
            with subprocess.Popen(["7z", "x", "-so", str(path)], stdout=subprocess.PIPE) as proc:
                for raw in mbox_records(proc.stdout):
                    yield name, None, None, raw
                if proc.wait() != 0:
                    raise OSError("7z extraction failed")

def records(db):
    for n, mid, blob in db.execute("SELECT number,message_id,data FROM articles WHERE code=220 ORDER BY number"):
        yield PRIMARY, n, mid, zlib.decompress(blob)
    yield from supplements()

def is_group(h):
    groups = [x.strip() for x in str(h.get("Newsgroups", "")).split(",")]
    return GROUP in groups

def has_cooker_delivery(h):
    # Independent Usenet mirrors also contain NNTP-only and crossposted articles.
    domains = ("linux-mandrake.com", "mandrakesoft.com", "mandrakelinux.com", "mandrivalinux.org", "mandriva.com", "mandriva.org", "zarb.org")
    hosts = "|".join(re.escape(domain) for domain in domains)
    address = re.compile(r"(?<![\w.+-])cooker@(?:(?:ml|lists)\.)?(?:" + hosts + r")(?![\w.-])", re.I)
    list_id = re.compile(r"<cooker\.(?:(?:ml|lists)\.)?(?:" + hosts + r")>", re.I)
    if list_id.search(str(h.get("List-Id") or "")):
        return True
    fields = ("List-Post", "X-Mailing-List", "Mailing-List", "X-BeenThere", "To", "Cc", "Original-To", "Original-Cc", "X-Original-To")
    return any(address.search(str(h.get(name) or "")) for name in fields)


def date_value(h):
    try:
        dt = parsedate_to_datetime(str(h.get("Date") or ""))
        return dt.replace(tzinfo=dt.tzinfo or datetime.timezone.utc).astimezone(datetime.timezone.utc)
    except (TypeError, OverflowError, ValueError, IndexError, OSError):
        return None

def write_record(out, raw, dt):
    date = dt or datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    stamp = date.strftime("%a %b %d %H:%M:%S %Y").encode("ascii")
    out.write(b"From MAILER-DAEMON " + stamp + b"\n")
    data = FROM_LINE.sub(rb">\1", raw.replace(b"\r\n", b"\n"))
    out.write(data)
    out.write(b"\n" if data.endswith(b"\n") else b"\n\n")

def verify_mbox(path, expected, public):
    count = 0
    with gzip.open(path, "rb") as stream:
        for raw in mbox_records(stream):
            h = head(raw)
            if not any(h.get(k) for k in ("Date", "From", "Message-ID", "Subject")):
                raise ValueError("Record missing mail headers")
            if public and opted_out(h):
                raise ValueError("Archive restriction in public export")
            count += 1
    if count != expected:
        raise ValueError(f"mbox re-read count {count} != {expected}")
    return count

def main(checkpoint=False):
    os.umask(0o077)
    numbers = {int(n) for n in (SOURCES / "gmane-article-numbers.txt").read_text().splitlines()}
    db = sqlite3.connect(f"file:{ROOT / 'articles.sqlite3'}?mode=ro", uri=True)
    db.execute("BEGIN")
    found = {n for n, in db.execute("SELECT number FROM articles WHERE code=220")}
    if (found - numbers) or (numbers != found and not checkpoint):
        raise RuntimeError(f"NNTP articles still needed: {len(numbers-found)} unexpected: {len(found-numbers)}")
    base = ROOT / "checkpoint" if checkpoint else ROOT
    base.mkdir(exist_ok=True)
    stage = base / "export-work"
    public = base / "public-files"
    local = base / "private-files"
    for directory in (stage, public, local):
        directory.mkdir(exist_ok=True)
    blocked = set()
    counts = collections.defaultdict(collections.Counter)
    for source, n, mid, raw in records(db):
        h = head(raw)
        counts[source]["input"] += 1
        if (source == PRIMARY or is_group(h)) and opted_out(h):
            blocked.update(identities(h, raw, mid))
            counts[source]["explicit_opt_out"] += 1
    print("Source pass finished", {k:dict(v) for k,v in counts.items()}, flush=True)
    seen = set()
    months = collections.Counter()
    private_name = "mandrake-cooker-gmane-all.mbox.gz"
    pub_count = 0
    with contextlib.ExitStack() as stack:
        def writer(name):
            return stack.enter_context(gzip.GzipFile(filename=str(stage/name), mode="wb", compresslevel=5, mtime=0))
        all_out = writer(private_name)
        pub_out = writer(PUBLIC_FILENAME)
        for source, n, mid, raw in records(db):
            h = head(raw)
            dt = date_value(h)
            if source == PRIMARY:
                write_record(all_out, raw, dt)
            elif not is_group(h):
                counts[source]["other_or_unidentified_group"] += 1
                continue
            keys = set(identities(h, raw, mid))
            if not keys.isdisjoint(blocked):
                counts[source]["withheld_by_archive_headers"] += 1
                continue
            if not keys.isdisjoint(seen):
                counts[source]["duplicate"] += 1
                continue
            if source != PRIMARY and not has_cooker_delivery(h):
                counts[source]["unverified_list_delivery"] += 1
                continue
            seen.update(keys)
            write_record(pub_out, raw, dt)
            pub_count += 1
            counts[source]["exported"] += 1
            months[dt.strftime("%Y-%m") if dt else "unknown"] += 1
    verify_mbox(stage/private_name, len(found), False)
    verify_mbox(stage/PUBLIC_FILENAME, pub_count, True)
    report = {
        "group": GROUP, "snapshot_date": "2026-12-03", "source_inventory_count": len(numbers),
        "status": "complete_gmane_snapshot" if numbers == found else "partial_gmane_snapshot",
        "source_articles_still_needed": len(numbers-found),
        "source_article_numbers_still_needed_range": [min(numbers-found), max(numbers-found)] if numbers-found else [],
        "source_article_number_range": [min(numbers), max(numbers)],
        "not_listed_within_range": (max(numbers)-min(numbers)+1)-len(numbers),
        "nntp_article_bodies_verified": len(found),
        "public_mbox_unique_messages": pub_count, "counts_by_source": counts,
        "messages_by_utc_month": dict(sorted(months.items())),
        "source_files": {k:v[0] for k,v in SUPPLEMENTS.items()},
        "public_mbox_sha256": digest(stage/PUBLIC_FILENAME),
        "public_mbox_bytes": (stage/PUBLIC_FILENAME).stat().st_size,
        "private_gmane_mbox_sha256": digest(stage/private_name),
        "public_mbox_format": "mboxrd with LF line endings, gzip; original message headers, MIME and body preserved",
        "coverage": "Counts refer to the named Gmane inventory. The status field indicates whether all listed articles were retrieved. Article number gaps do not establish historical loss. The public mbox excludes archive opt-outs and duplicates. Additional Usenet-only records require an explicit Cooker delivery header before inclusion."
    }
    (stage/"coverage.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    (stage/"SHA256SUMS").write_text(f"{report['public_mbox_sha256']}  {PUBLIC_FILENAME}\n")
    (stage/private_name).replace(local/private_name)
    (local/"SHA256SUMS").write_text(f"{report['private_gmane_mbox_sha256']}  {private_name}\n")
    for name in (PUBLIC_FILENAME, "coverage.json", "SHA256SUMS"):
        (stage/name).replace(public/name)
    print("Verified snapshot", len(found), "articles; public", pub_count, "unique posts", flush=True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", action="store_true", help="Write a separate, explicitly partial snapshot of the records currently on disk")
    main(parser.parse_args().checkpoint)
