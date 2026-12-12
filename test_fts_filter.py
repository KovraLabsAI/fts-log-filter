"""Unit tests for fts_filter.py (standard library unittest only).

Run: python3 -m unittest -v test_fts_filter
Set FTS_FILTER_MODULE=/path/to/copy.py to test a different copy of the script.
"""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MOD_PATH = os.environ.get("FTS_FILTER_MODULE", os.path.join(HERE, "fts_filter.py"))
spec = importlib.util.spec_from_file_location("fts_filter_under_test", MOD_PATH)
ff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ff)


def call(argv, stdin=b""):
    out = io.StringIO()
    old = sys.stdin
    sys.stdin = io.TextIOWrapper(io.BytesIO(stdin))
    try:
        with contextlib.redirect_stdout(out):
            code = ff.main(argv)
    finally:
        sys.stdin = old
    return code, out.getvalue()


class FtsFilterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        noise = "".join("ok line %d all good\n" % i for i in range(2000))
        self.log = (noise + "AssertionError: expected 3 got 4\n" + noise
                    + "FAILED tests/test_x.py::test_add\n" + "done\n").encode()

    def tearDown(self):
        self.tmp.cleanup()

    def test_fts5_available(self):
        code, out = call(["check"])
        self.assertIn("fts5 unicode61: available", out)

    def test_digest_finds_buried_errors(self):
        code, out = call(["ingest", "--db", self.db], self.log)
        self.assertIn("AssertionError: expected 3 got 4", out)
        self.assertIn("FAILED tests/test_x.py::test_add", out)
        self.assertNotIn("ok line 1500 all good", out)

    def test_digest_is_small(self):
        code, out = call(["ingest", "--db", self.db, "--budget", "3000"], self.log)
        self.assertLessEqual(len(out.encode()), 3000 + 80)
        self.assertLess(len(out.encode()), len(self.log) / 20)

    def test_line_numbers_are_exact(self):
        call(["ingest", "--db", self.db], self.log)
        code, out = call(["show", "--db", self.db, "1", "2001"])
        self.assertEqual(out.strip(), "2001: AssertionError: expected 3 got 4")

    def test_search_custom_query(self):
        call(["ingest", "--db", self.db], self.log)
        code, out = call(["search", "--db", self.db, "1", "test_add"])
        self.assertIn("4002> FAILED tests/test_x.py::test_add", out)

    def test_query_with_fts_syntax_chars_is_safe(self):
        call(["ingest", "--db", self.db], self.log)
        code, out = call(["search", "--db", self.db, "1", 'foo:bar AND ( "x" NEAR'])
        self.assertEqual(code, 0)

    def test_run_keeps_exit_code(self):
        code, out = call(["run", "--db", self.db, "--passthrough", "0", "--", sys.executable, "-c",
                          "import sys; print('boom error'); sys.exit(3)"])
        self.assertEqual(code, 3)
        self.assertIn("exit 3", out)
        self.assertIn("boom error", out)

    def test_grep_summary(self):
        g = "".join("src/a.py:%d:x = 1\n" % i for i in range(50)) + "src/b.py:1:y\n"
        code, out = call(["ingest", "--db", self.db, "--passthrough", "0"], g.encode())
        self.assertIn("grep-style output, 2 files; top: src/a.py(50)", out)

    def test_small_output_passes_through_unchanged(self):
        small = b"FAILED one thing\nok\n"
        code, out = call(["ingest", "--db", self.db], small)
        self.assertEqual(out, small.decode())

    def test_digest_never_larger_than_raw(self):
        mid = b"".join(b"error %d\n" % i for i in range(700))  # ~6 KB, every line a hit
        code, out = call(["ingest", "--db", self.db, "--passthrough", "0"], mid)
        self.assertLessEqual(len(out.encode()), len(mid))

    def test_long_line_keeps_window_around_match(self):
        line = "lib/min.js:1:" + "x" * 5000 + "deprecatedApi()" + "y" * 5000
        data = (line + "\n") * 1 + "".join("filler %d\n" % i for i in range(600))
        code, out = call(["ingest", "--db", self.db, "-q", "deprecated"], data.encode())
        self.assertIn("deprecatedApi()", out)
        self.assertIn("lib/min.js:1:", out)


if __name__ == "__main__":
    unittest.main()
