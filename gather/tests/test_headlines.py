#!/usr/bin/env python3
# /// script
# dependencies = ["pyyaml"]
# ///
"""Tests of gather/headlines.py's reply parsing.  Run: uv run gather/tests/test_headlines.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import headlines  # noqa: E402

ids = {"2026-01-01-a", "2026-01-02-b"}
reply = '''{"id": "2026-01-01-a", "headline": "One \\"quoted\\" thing happens."}
{"id":"2026-01-02-b",""headline":"A stray quote in the key"}'''
checks = {
    "lines parsed, stray quote around a key tolerated, final stop dropped":
        headlines.parse(reply, ids) == {"2026-01-01-a": 'One "quoted" thing happens', "2026-01-02-b": "A stray quote in the key"},
    "an id not asked for is dropped": headlines.parse(reply, {"2026-01-02-b"}) == {"2026-01-02-b": "A stray quote in the key"},
    "an id given twice is dropped": headlines.parse(reply + "\n" + reply.splitlines()[0], ids) == {"2026-01-02-b": "A stray quote in the key"},
    "an unescaped quote does not truncate a headline into a valid one":
        headlines.parse('{"id": "2026-01-01-a", "headline": "The "best" result"}', ids) == {},
}
for name, ok in checks.items():
    print(("ok   " if ok else "FAIL ") + name)
sys.exit(not all(checks.values()))
