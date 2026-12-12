# fts_filter.py: keep raw tool logs out of your agent's context

Kovra Labs build, 2026-12-10.

Coding agents run `grep`, test suites, `curl` and builds, and the raw output lands in
the context window. `fts_filter.py` sits in between: it stores every output line in a
local SQLite FTS5 index and prints only a short digest (size, exit code, hit counts,
the most relevant lines, the last lines). The full log stays searchable afterwards, so
the agent can ask for more instead of reading everything.

- One file, about 300 lines, Python standard library only (`sqlite3`, `argparse`, `re`, `subprocess`).
- Tested here on Python 3.12.3 with SQLite 3.45.1 (FTS5 `unicode61` and `trigram` both available).
- Measured results with exact commands: see [RESULTS.md](RESULTS.md).

## Install

```bash
# copy the single file anywhere on your PATH
cp fts_filter.py ~/.local/bin/fts_filter.py && chmod +x ~/.local/bin/fts_filter.py
# check that your Python's sqlite3 has FTS5
python3 fts_filter.py check
```

Expected output of `check` on this machine:

```
python 3.12.3 | sqlite 3.45.1
fts5 unicode61: available
fts5 trigram  : available
```

## Use

```bash
# run a command through the filter (exit code of the command is passed through)
python3 fts_filter.py run -- python3 -m unittest -v

# or pipe any output in
grep -rn "function" node_modules | python3 fts_filter.py ingest -q "deprecated"

# rank lines by your own words (OR); quote phrases
python3 fts_filter.py run -q 'timeout "connection refused"' -- curl -sSv https://example.com

# later: pull more from a stored run without rerunning it
python3 fts_filter.py list
python3 fts_filter.py search 2 "playwright deprecated"
python3 fts_filter.py show 2 5090-5095
```

Default query when you pass no `-q`: `error fail fatal exception traceback assert panic
denied refused timeout segfault abort warn missing "not found"`.

Options for `run` and `ingest`:

| Flag | Default | Meaning |
| --- | --- | --- |
| `-q/--query` | error words above | words that rank lines (bm25), OR-ed |
| `--max-hits` | 25 | ranked lines shown |
| `-C/--context` | 1 | lines shown around each hit |
| `--tail` | 8 | last lines always shown (test summaries live there) |
| `--budget` | 6000 | hard cap on digest size in bytes |
| `--passthrough` | 4096 | output at or below this size is printed unchanged |
| `--db` | `~/.cache/fts_filter/logs.db` or `$FTS_FILTER_DB` | index file |

Telling an agent to use it (paste into AGENTS.md / CLAUDE.md):

```
For shell commands that may print more than ~4 KB (tests, grep -r, builds, curl -v),
run them as: python3 fts_filter.py run -- <command>
Then use `fts_filter.py search <run> "<words>"` or `show <run> A-B` to read more.
```

## How it works

1. Every line goes into a plain table plus an FTS5 table with the `trigram` tokenizer,
   so `error` also matches `AssertionError` (falls back to `unicode61` if trigram is missing).
2. User words are quoted before `MATCH`, so FTS5 syntax characters in a query cannot break it.
3. Lines are ranked with `bm25()`, shown in file order with line numbers, plus the tail.
4. Long lines (minified JS) are cut to 240 chars around the first matching word.
5. grep-style output (`path:line:`) gets a per-file hit count.
6. Small output is passed through unchanged, and a digest is never larger than the raw output.

## Real limits

- Small logs gain nothing: under 4 KB the output is passed through as is (we measured a
  digest that was 21% larger than a 2 KB raw log before adding this rule; see RESULTS.md).
- It is ranking, not understanding. If the important line uses none of the query words,
  it only shows up when it is in the last `--tail` lines. In our curl test the digest
  showed 13 of the 30 commit `"message"` lines because `--max-hits 25` is shared by all words.
- Token numbers in RESULTS.md are estimates (bytes / 4), not a real tokenizer count.
- The index grows forever in `~/.cache/fts_filter/logs.db`. Delete the file to reset.
- `run` buffers the whole output in memory and prints nothing until the command ends.
- Output is decoded as UTF-8 with replacement; binary output is not useful here.
- It stores logs on disk. Do not run it on output that contains secrets you do not want kept.

## Tests

```bash
python3 -m unittest -v test_fts_filter     # 11 tests, standard library only
bash bench/bench.sh                         # regenerates every number in RESULTS.md
```

## One-liner for a post

A 300-line stdlib Python script that indexes tool output in SQLite FTS5 and hands your
coding agent a short digest: on a real 6.9 MB grep the agent saw 5.2 KB, about 1,300
tokens instead of about 1.7 million (bytes/4 estimate).

Inspired by the SQLite FTS5 approach of the context-mode project (github.com/mksglu/context-mode).
No code was copied from it.
