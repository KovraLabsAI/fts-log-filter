#!/usr/bin/env python3
"""fts_filter.py - keep raw tool logs out of a coding agent's context window.

Runs a command (or reads stdin), stores every output line in a local SQLite
FTS5 index, and prints only a short digest: size, exit code, hit counts and
the most relevant lines for a query. The full log stays searchable later
with `search` and `show`, so nothing is lost, it just is not dumped into the
prompt.

Python standard library only. Needs an sqlite3 build with FTS5
(check with: python3 fts_filter.py check).

Usage:
  python3 fts_filter.py run [opts] -- CMD [ARGS...]   run CMD, index, print digest
  CMD | python3 fts_filter.py ingest [opts]          index stdin, print digest
  python3 fts_filter.py search RUN_ID QUERY          ranked matching lines
  python3 fts_filter.py show RUN_ID START[-END]      raw lines by number
  python3 fts_filter.py list                         recent runs
  python3 fts_filter.py check                        report FTS5 / trigram support
"""
import argparse
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter

DEFAULT_QUERY = ("error fail fatal exception traceback assert panic "
                 "denied refused timeout segfault abort warn missing \"not found\"")
DEFAULT_DB = os.environ.get(
    "FTS_FILTER_DB",
    os.path.join(os.path.expanduser("~"), ".cache", "fts_filter", "logs.db"))
MAX_LINE_CHARS = 240
GREP_LINE = re.compile(r"^([^:\s][^:]*):(\d+):")


def connect(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS runs(
        id INTEGER PRIMARY KEY, label TEXT, started REAL, exit_code INTEGER,
        n_lines INTEGER, n_bytes INTEGER, tokenizer TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS lines(run_id INTEGER, n INTEGER, text TEXT,"
               " PRIMARY KEY(run_id, n))")
    have = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    if "lines_fts" not in have:
        # trigram = substring match ("error" hits "AssertionError"); needs SQLite >= 3.34
        try:
            db.execute("CREATE VIRTUAL TABLE lines_fts USING fts5(text, run_id UNINDEXED,"
                       " n UNINDEXED, tokenize='trigram')")
        except sqlite3.OperationalError:
            db.execute("CREATE VIRTUAL TABLE lines_fts USING fts5(text, run_id UNINDEXED,"
                       " n UNINDEXED, tokenize='unicode61')")
    return db


def tokenizer_of(db):
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name='lines_fts'").fetchone()[0]
    return "trigram" if "trigram" in sql else "unicode61"


def fts_query(text, tok):
    """Turn free text into a safe FTS5 OR query. Quoted phrases are kept whole."""
    terms = re.findall(r'"([^"]+)"|(\S+)', text)
    out = []
    for phrase, word in terms:
        t = (phrase or word).replace('"', "")
        if not t:
            continue
        if tok == "trigram" and len(t) < 3:
            continue  # trigram cannot match terms shorter than 3 chars
        suffix = "*" if tok != "trigram" else ""
        out.append('"%s"%s' % (t, suffix))
    return " OR ".join(out)


def store(db, label, data, exit_code):
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    cur = db.execute("INSERT INTO runs(label, started, exit_code, n_lines, n_bytes, tokenizer)"
                     " VALUES(?,?,?,?,?,?)",
                     (label, time.time(), exit_code, len(lines), len(data), tokenizer_of(db)))
    run_id = cur.lastrowid
    rows = [(run_id, i + 1, ln) for i, ln in enumerate(lines)]
    db.executemany("INSERT INTO lines(run_id, n, text) VALUES(?,?,?)", rows)
    db.executemany("INSERT INTO lines_fts(text, run_id, n) VALUES(?,?,?)",
                   [(t, r, n) for r, n, t in rows])
    db.commit()
    return run_id, lines


def ranked_hits(db, run_id, query, limit):
    q = fts_query(query, tokenizer_of(db))
    if not q:
        return []
    return [r[0] for r in db.execute(
        "SELECT n FROM lines_fts WHERE lines_fts MATCH ? AND run_id = ?"
        " ORDER BY bm25(lines_fts) LIMIT ?", (q, run_id, limit))]


def term_counts(db, run_id, query):
    tok = tokenizer_of(db)
    counts = []
    for phrase, word in re.findall(r'"([^"]+)"|(\S+)', query):
        t = phrase or word
        q = fts_query('"%s"' % t, tok)
        if not q:
            continue
        c = db.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH ? AND run_id = ?",
                       (q, run_id)).fetchone()[0]
        if c:
            counts.append((t, c))
    return counts


def query_terms(query):
    return [(p or w).lower() for p, w in re.findall(r'"([^"]+)"|(\S+)', query) if len(p or w) >= 3]


def clip(s, terms=()):
    """Shorten a long line, keeping a window around the first query term it contains."""
    if len(s) <= MAX_LINE_CHARS:
        return s
    low = s.lower()
    pos = min([i for i in (low.find(t.rstrip("*")) for t in terms) if i >= 0] or [-1])
    if pos < 0 or pos < MAX_LINE_CHARS - 40:
        return s[:MAX_LINE_CHARS] + " [...%d chars]" % (len(s) - MAX_LINE_CHARS)
    head = 80  # keep the start (file path, line number) plus a window around the match
    start = max(head, pos - 60)
    end = min(len(s), start + MAX_LINE_CHARS - head)
    return "%s [...] %s%s" % (s[:head], s[start:end], " [...]" if end < len(s) else "")


def digest(db, run_id, lines, label, exit_code, n_bytes, query, max_hits, context, tail, budget,
           raw=b"", passthrough=4096):
    # Small output is cheaper as-is: a digest would only add headers.
    if n_bytes <= passthrough:
        return raw.decode("utf-8", errors="replace")
    out = []
    ec = "n/a" if exit_code is None else str(exit_code)
    out.append("[fts_filter] run %d | %s | exit %s | %d lines | %d bytes raw"
               % (run_id, label, ec, len(lines), n_bytes))
    counts = term_counts(db, run_id, query)
    if counts:
        out.append("hits: " + ", ".join("%s=%d" % c for c in counts))
    grep_like = [m.group(1) for m in map(GREP_LINE.match, lines) if m]
    if lines and len(grep_like) > len(lines) / 2:
        top = Counter(grep_like).most_common(8)
        out.append("grep-style output, %d files; top: %s" % (
            len(set(grep_like)), ", ".join("%s(%d)" % t for t in top)))

    hits = ranked_hits(db, run_id, query, max_hits)
    terms = query_terms(query)
    keep = set()
    for n in hits:
        keep.update(range(max(1, n - context), min(len(lines), n + context) + 1))
    tail_start = max(1, len(lines) - tail + 1)
    tail_set = set(range(tail_start, len(lines) + 1)) if tail else set()

    body = []
    prev = 0
    for n in sorted(keep - tail_set):
        if n != prev + 1:
            body.append("  ...")
        body.append("%6d%s %s" % (n, ">" if n in hits else ":",
                                   clip(lines[n - 1], terms if n in hits else ())))
        prev = n
    if body:
        out.append("-- top %d matching lines (of query) --" % len(hits))
        out.extend(body)
    if tail_set:
        out.append("-- last %d lines --" % len(tail_set))
        out.extend("%6d: %s" % (n, clip(lines[n - 1])) for n in sorted(tail_set))
    out.append("[more: fts_filter.py search %d \"<words>\" | fts_filter.py show %d A-B]"
               % (run_id, run_id))

    text = "\n".join(out) + "\n"
    raw = text.encode("utf-8")
    if len(raw) > budget:
        text = raw[:budget].decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
        text += "\n[digest cut at %d bytes; use search/show for the rest]\n" % budget
    if len(text.encode("utf-8")) >= n_bytes:  # never hand back more than the raw output
        return raw.decode("utf-8", errors="replace")
    return text


def add_digest_opts(p):
    p.add_argument("--db", default=DEFAULT_DB, help="index file (default %(default)s)")
    p.add_argument("-q", "--query", default=DEFAULT_QUERY,
                   help="words to rank lines by (OR). Default: error/fail/... terms")
    p.add_argument("--max-hits", type=int, default=25, help="ranked lines to show")
    p.add_argument("-C", "--context", type=int, default=1, help="lines around each hit")
    p.add_argument("--tail", type=int, default=8, help="always show the last N lines")
    p.add_argument("--budget", type=int, default=6000, help="max digest size in bytes")
    p.add_argument("--label", default=None, help="name for this run")
    p.add_argument("--passthrough", type=int, default=4096,
                   help="print output unchanged when it is at most this many bytes")


def cmd_run(a):
    if not a.cmd:
        sys.exit("fts_filter: give a command after --")
    cmd = a.cmd[1:] if a.cmd[0] == "--" else a.cmd
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    db = connect(a.db)
    label = a.label or " ".join(cmd)[:120]
    run_id, lines = store(db, label, proc.stdout, proc.returncode)
    sys.stdout.write(digest(db, run_id, lines, label, proc.returncode, len(proc.stdout),
                            a.query, a.max_hits, a.context, a.tail, a.budget,
                            proc.stdout, a.passthrough))
    return proc.returncode


def cmd_ingest(a):
    data = sys.stdin.buffer.read()
    db = connect(a.db)
    label = a.label or "stdin"
    run_id, lines = store(db, label, data, None)
    sys.stdout.write(digest(db, run_id, lines, label, None, len(data),
                            a.query, a.max_hits, a.context, a.tail, a.budget,
                            data, a.passthrough))
    return 0


def cmd_search(a):
    db = connect(a.db)
    hits = ranked_hits(db, a.run_id, a.query, a.limit)
    for n in sorted(hits):
        t = db.execute("SELECT text FROM lines WHERE run_id=? AND n=?", (a.run_id, n)).fetchone()[0]
        print("%6d> %s" % (n, clip(t, query_terms(a.query))))
    if not hits:
        print("[no match for %r in run %d]" % (a.query, a.run_id))
    return 0


def cmd_show(a):
    db = connect(a.db)
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", a.range)
    if not m:
        sys.exit("fts_filter: range must be N or A-B")
    lo = int(m.group(1))
    hi = int(m.group(2) or lo)
    for n, t in db.execute("SELECT n, text FROM lines WHERE run_id=? AND n BETWEEN ? AND ?"
                           " ORDER BY n", (a.run_id, lo, hi)):
        print("%6d: %s" % (n, t))
    return 0


def cmd_list(a):
    db = connect(a.db)
    for r in db.execute("SELECT id, exit_code, n_lines, n_bytes, label FROM runs"
                        " ORDER BY id DESC LIMIT 20"):
        print("%4d  exit=%s  %6d lines  %8d bytes  %s" % r)
    return 0


def cmd_check(a):
    db = sqlite3.connect(":memory:")
    print("python", sys.version.split()[0], "| sqlite", sqlite3.sqlite_version)
    ok = 0
    for tok in ("unicode61", "trigram"):
        try:
            db.execute("CREATE VIRTUAL TABLE t_%s USING fts5(x, tokenize='%s')" % (tok, tok))
            print("fts5 %-9s: available" % tok)
        except sqlite3.OperationalError as e:
            print("fts5 %-9s: NOT available (%s)" % (tok, e))
            ok += 1
    return 0 if ok < 2 else 1


def main(argv=None):
    p = argparse.ArgumentParser(description="Index tool output in SQLite FTS5, print a short digest.")
    sub = p.add_subparsers(dest="sub", required=True)
    r = sub.add_parser("run", help="run a command and digest its output")
    add_digest_opts(r)
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    i = sub.add_parser("ingest", help="digest stdin")
    add_digest_opts(i)
    s = sub.add_parser("search", help="ranked lines of a stored run")
    s.add_argument("--db", default=DEFAULT_DB)
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("run_id", type=int)
    s.add_argument("query")
    sh = sub.add_parser("show", help="raw lines of a stored run")
    sh.add_argument("--db", default=DEFAULT_DB)
    sh.add_argument("run_id", type=int)
    sh.add_argument("range")
    ls = sub.add_parser("list", help="recent runs")
    ls.add_argument("--db", default=DEFAULT_DB)
    sub.add_parser("check", help="report FTS5 support")
    a = p.parse_args(argv)
    return {"run": cmd_run, "ingest": cmd_ingest, "search": cmd_search, "show": cmd_show,
            "list": cmd_list, "check": cmd_check}[a.sub](a)


if __name__ == "__main__":
    sys.exit(main())
