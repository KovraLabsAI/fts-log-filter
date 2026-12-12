# RESULTS: fts_filter.py before/after, measured 2026-12-10

Status: DRAFT. Every number below comes from commands run on this server on 2026-12-10
(Europe/Rome afternoon). Nothing is projected or copied from another project.

## Environment

```
$ python3 fts_filter.py check
python 3.12.3 | sqlite 3.45.1
fts5 unicode61: available
fts5 trigram  : available
```

Host: Linux aarch64 (Ubuntu, kernel 7.0.0-1020-oracle), 2 CPUs. Script under test:
`fts_filter.py`, 299 lines, sha256 `da0f9a9f708e7781f272b667868b85a887bbca7929f6f9cc4aa616b5a46c325f`.

## How to reproduce

```bash
cd /home/ubuntu/omb-stack/workspace/builds/2026-12-10-fts-log-filter
python3 -m unittest -v test_fts_filter   # unit tests
bash bench/bench.sh                       # regenerates bench/raw, bench/digest, bench/results.tsv
```

`bench/bench.sh` generates five real outputs, then pipes each one through
`python3 fts_filter.py ingest` and measures both sides with `wc -c`.

| Case | Exact command that produced the raw output | Query (`-q`) |
| --- | --- | --- |
| 1 failing test suite | `FTS_FILTER_MODULE=bench/fts_filter_injected_bug.py python3 -m unittest -v test_fts_filter` | default |
| 2 big grep | `grep -rn "function" ../node_modules` (real `builds/node_modules`: gsap 3.12.5, playwright 1.65.2) | `deprecated` |
| 3 npm build | `npm ci --loglevel verbose --prefer-offline --ignore-scripts --no-audit --no-fund` on a copy of `builds/package.json` + lock | default |
| 3b pip build | `pip install -v --no-cache-dir --no-binary :all: six==1.17.0` in a fresh venv (builds the wheel from source) | default |
| 4 curl | `curl -sSv "https://api.github.com/repos/python/cpython/commits?per_page=30"` | `HTTP/2 x-ratelimit-remaining "message"` |

Case 1 note: the failures are real test failures, but the bug is injected on purpose.
`bench.sh` copies `fts_filter.py` and changes one line (`i + 1` to `i`, an off-by-one in
line numbering) so that the suite has something to fail on. 3 of 11 tests fail.

Token estimate method: tokens ~= bytes / 4, rounded up. This is a rule of thumb, not a
tokenizer count. Real counts differ by model and by content (minified JS tokenizes worse).

## Results (bench/results.tsv, final run)

| Case | Raw bytes | Digest bytes | Raw tokens (est.) | Digest tokens (est.) | Reduction | Filter time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 failing unittest suite | 3,606 | 3,606 | 902 | 902 | 0.0% (passthrough) | 0.06 s |
| 2 grep over node_modules | 6,917,100 | 5,240 | 1,729,275 | 1,310 | 99.9% | 1.54 s |
| 3 npm ci verbose | 957 | 957 | 240 | 240 | 0.0% (passthrough) | 0.08 s |
| 3b pip build from source | 8,560 | 3,392 | 2,140 | 848 | 60.4% | 0.08 s |
| 4 curl -v GitHub API | 174,112 | 3,677 | 43,528 | 920 | 97.9% | 0.16 s |
| Total | 7,104,335 | 16,872 | | | 99.8% | |

Case 4 bytes change between runs by a few bytes (174,137 in the previous run, 174,112 in this one) (live API, rate limit headers).
Case 3b bytes change slightly with pip's temp paths. Filter time = wall clock of the
`ingest` call including Python startup, measured with `date +%s.%N`.

## Did the digest keep what matters? (recall checks)

```
$ grep -ci deprecated bench/raw/2_grep_node_modules.log      -> 5
  digest header                                              -> hits: deprecated=5   (all 5 shown)
$ grep -ci error bench/raw/3b_pip_build_verbose.log         -> 2
$ grep -ci warn  bench/raw/3b_pip_build_verbose.log         -> 11
  digest header                                              -> hits: error=2, warn=11
  digest tail                                                -> "Successfully installed six-1.17.0"
$ grep -c '"message"' bench/raw/4_curl_github_api.log       -> 30
$ grep -c '> .*"message"' bench/digest/4_curl_github_api.txt -> 13   (capped by --max-hits 25)
$ cmp bench/raw/1_unittest_fail.log bench/digest/1_unittest_fail.txt -> identical (passthrough)
```

`run` mode with the exit code passed through (passthrough off to force a digest):

```
$ python3 fts_filter.py run --label failing-suite --passthrough 0 -- \
    env FTS_FILTER_MODULE=$PWD/bench/fts_filter_injected_bug.py python3 -m unittest test_fts_filter
exit=1        (same exit code as the test suite)
[fts_filter] run 6 | failing-suite | exit 1 | 32 lines | 2526 bytes raw
hits: error=5, fail=6, traceback=3, assert=7, not found=2
```

Unit tests on the final script:

```
$ python3 -m unittest -v test_fts_filter
...
Ran 11 tests in 0.349s
OK
```

The `unicode61` fallback (for SQLite builds without trigram) was checked by hand: an index
created with `tokenize='unicode61'` found `tests FAILED badly` and `Traceback x` buried in
a 13,812-byte, 2,003-line input. It is not covered by the unit tests.

## Bugs found while testing (real, kept for content)

1. **Digest bigger than the log.** First version, case 1 (then 2,068 bytes raw) produced a
   2,503-byte digest: 21% larger, because headers and line numbers cost more than they save
   on small output. Fix: `--passthrough 4096` (small output printed unchanged) plus a hard
   rule that a digest is never larger than the raw bytes. Test: `test_digest_never_larger_than_raw`.
2. **Match hidden in minified lines.** In case 2 the word `deprecated` sat about 120,000
   characters into a minified JS line, and the 240-char clip showed only the start of the
   line, so the agent saw a "hit" with no visible match. Fix: clip keeps the file path plus a
   window around the first matching word. Test: `test_long_line_keeps_window_around_match`.
3. **Phrase split.** The default query had `not found` as two words, so lines with just
   "not" were counted. Fix: quoted phrase `"not found"`.

## Files

- `bench/raw/` raw outputs (case 2 gzipped: `2_grep_node_modules.log.gz`, 6,917,100 bytes uncompressed)
- `bench/digest/` what the agent would see for each case
- `bench/results.tsv` the table above as produced by `bench.sh`
