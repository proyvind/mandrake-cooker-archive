"""Resume a read-only NNTP snapshot of the public Mandrake Cooker group."""
import contextlib
import fcntl
import os
from pathlib import Path
import socket
import sqlite3
import time
import zlib

ROOT = Path(__file__).resolve().parent
GROUP = "gmane.linux.mandrake.cooker.devel"
BATCH = 48

@contextlib.contextmanager
def connection():
    with socket.create_connection(("news.gmane.io", 119), timeout=75) as sock:
        with sock.makefile("rb", buffering=128 * 1024) as stream:
            welcome = stream.readline()
            if not welcome.startswith((b"200 ", b"201 ")):
                raise OSError(f"NNTP welcome: {welcome!r}")
            sock.sendall(f"GROUP {GROUP}\r\n".encode())
            reply = stream.readline().split()
            if not reply or reply[0] != b"211" or reply[-1].decode() != GROUP:
                raise OSError(f"Cannot select list: {reply!r}")
            yield sock, stream

def article(stream, requested):
    reply = stream.readline()
    fields = reply.rstrip(b"\r\n").split(maxsplit=3)
    if fields and fields[0] in (b"423", b"430"):
        return (requested, None, None, int(fields[0]))
    if len(fields) < 3 or fields[0] != b"220" or int(fields[1]) != requested:
        raise OSError(f"Unexpected article response: {reply[:250]!r}")
    raw = bytearray()
    for line in stream:
        if line == b".\r\n":
            break
        if line.startswith(b".."):
            line = line[1:]
        raw.extend(line)
    else:
        raise EOFError("NNTP response ended inside an article")
    if b"\r\n\r\n" not in raw:
        raise ValueError(f"Incomplete message {requested}")
    return requested, fields[2].decode("ascii", "surrogateescape").encode("utf-8", "backslashreplace").decode(), zlib.compress(raw, 2), 220

def main():
    os.umask(0o077)
    lock = (ROOT / "fetch.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    numbers = [int(n) for n in (ROOT / "sources/gmane-article-numbers.txt").read_bytes().splitlines()]
    if numbers != sorted(set(numbers)) or not numbers:
        raise ValueError("Invalid LISTGROUP inventory")
    db = sqlite3.connect(ROOT / "articles.sqlite3")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS articles(number INTEGER PRIMARY KEY, message_id TEXT, data BLOB, code INTEGER NOT NULL)")
    db.commit()
    done = {n for n, in db.execute("SELECT number FROM articles")}
    todo = [n for n in reversed(numbers) if n not in done]
    total_done = len(numbers) - len(todo)
    print(f"Snapshot contains {len(numbers)} listed articles. Already processed {total_done}.", flush=True)
    index, failures, last_report = 0, 0, time.monotonic()
    while index < len(todo):
        try:
            with connection() as (sock, stream):
                while index < len(todo):
                    batch = todo[index:index + BATCH]
                    sock.sendall(b"".join(f"ARTICLE {n}\r\n".encode() for n in batch))
                    result = [article(stream, n) for n in batch]
                    with db:
                        db.executemany("INSERT INTO articles VALUES(?,?,?,?)", result)
                    index += len(batch)
                    failures = 0
                    if time.monotonic() - last_report > 30:
                        print(f"Processed {total_done + index}/{len(numbers)}", flush=True)
                        last_report = time.monotonic()
        except (OSError, EOFError) as e:
            failures += 1
            print(f"Archive connection: {e}. Retrying from committed batch.", flush=True)
            if "download quota exceeded" in str(e).lower():
                print("Gmane download quota reached; next attempt in 30 minutes.", flush=True)
                time.sleep(1800)
            else:
                time.sleep(min(180, 3 * 2 ** min(failures, 6)))
    print("Final NNTP counts", db.execute("SELECT code,count(*) FROM articles GROUP BY code").fetchall(), flush=True)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()

if __name__ == "__main__":
    main()
