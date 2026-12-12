#!/usr/bin/env bash
# Before/after benchmark for fts_filter.py on real noisy output generated on this machine.
# Usage: bash bench/bench.sh        (run from the build folder)
# Writes raw logs to bench/raw/, digests to bench/digest/, table to bench/results.tsv
set -u
cd "$(dirname "$0")/.."
B=bench
rm -rf "$B/raw" "$B/digest" "$B/bench.db" "$B/npm-scratch"
mkdir -p "$B/raw" "$B/digest"
export FTS_FILTER_DB="$PWD/$B/bench.db"

# 1) unittest suite against a copy of the script with a deliberately injected off-by-one bug
cp fts_filter.py "$B/fts_filter_injected_bug.py"
sed -i 's/rows = \[(run_id, i + 1, ln)/rows = [(run_id, i, ln)/' "$B/fts_filter_injected_bug.py"
FTS_FILTER_MODULE="$PWD/$B/fts_filter_injected_bug.py" \
  python3 -m unittest -v test_fts_filter > "$B/raw/1_unittest_fail.log" 2>&1
echo "1_unittest_fail exit=$?"

# 2) large recursive grep over the real node_modules folder of builds/
grep -rn "function" ../node_modules > "$B/raw/2_grep_node_modules.log" 2>&1
echo "2_grep exit=$?"

# 3) verbose npm install of the real builds/ package.json in a scratch copy
mkdir -p "$B/npm-scratch"
cp ../package.json ../package-lock.json "$B/npm-scratch/"
(cd "$B/npm-scratch" && npm ci --loglevel verbose --prefer-offline --ignore-scripts --no-audit --no-fund) \
  > "$B/raw/3_npm_ci_verbose.log" 2>&1
echo "3_npm exit=$?"
rm -rf "$B/npm-scratch"

# 3b) verbose pip build from source (sdist) of six 1.17.0 into a throwaway venv
rm -rf /tmp/fts-bench-venv && python3 -m venv /tmp/fts-bench-venv
/tmp/fts-bench-venv/bin/pip install -v --no-cache-dir --no-binary :all: six==1.17.0 \
  > "$B/raw/3b_pip_build_verbose.log" 2>&1
echo "3b_pip exit=$?"
rm -rf /tmp/fts-bench-venv

# 4) verbose curl of a public JSON API (headers + body)
curl -sSv "https://api.github.com/repos/python/cpython/commits?per_page=30" \
  > "$B/raw/4_curl_github_api.log" 2>&1
echo "4_curl exit=$?"

q_for() {
  case "$1" in
    2_grep_node_modules) echo "deprecated";;
    4_curl_github_api) echo "HTTP/2 x-ratelimit-remaining \"message\"";;
    *) echo "";;
  esac
}

printf "case\traw_bytes\tdigest_bytes\traw_tokens_est\tdigest_tokens_est\treduction_pct\tseconds\n" > "$B/results.tsv"
for f in "$B"/raw/*.log; do
  name=$(basename "$f" .log)
  q=$(q_for "$name")
  t0=$(date +%s.%N)
  if [ -n "$q" ]; then
    python3 fts_filter.py ingest --label "$name" -q "$q" < "$f" > "$B/digest/$name.txt"
  else
    python3 fts_filter.py ingest --label "$name" < "$f" > "$B/digest/$name.txt"
  fi
  rc=$?
  t1=$(date +%s.%N)
  raw=$(wc -c < "$f"); dig=$(wc -c < "$B/digest/$name.txt")
  python3 - "$name" "$raw" "$dig" "$t0" "$t1" "$rc" >> "$B/results.tsv" <<'EOF'
import sys
n, raw, dig, t0, t1, rc = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5]), sys.argv[6]
assert rc == "0", "fts_filter failed on " + n
# token estimate = bytes / 4, rounded up (a rule of thumb, not a real tokenizer)
print("%s\t%d\t%d\t%d\t%d\t%.1f\t%.2f" % (n, raw, dig, -(-raw // 4), -(-dig // 4), 100 * (1 - dig / raw), t1 - t0))
EOF
done
cat "$B/results.tsv"

# keep the folder small: compress the 6.9 MB grep log, drop the index
gzip -f "$B/raw/2_grep_node_modules.log"
rm -f "$B/bench.db"
rm -rf "$B/__pycache__" __pycache__
