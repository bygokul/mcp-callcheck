import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from callcheck import Finding, catalog, compare, main, read

EXAMPLES = Path(__file__).parent / "examples"


def tool(**rules):
    return {"tools": [{"name": "search", "inputSchema": {"type": "object", **rules}}]}


class Contracts(unittest.TestCase):
    def setUp(self):
        self.before = catalog(tool())
        self.calls = [{"name": "search"}]

    def test_added_optional_property(self):
        new = catalog(tool(properties={"year": {"type": "integer"}}))
        self.assertEqual(compare(self.before, new, self.calls), [])

    def test_new_required_key(self):
        new = catalog(tool(required=["year"]))
        self.assertEqual(compare(self.before, new, self.calls),
                         [Finding(1, "search", "required")])

    def test_tool_removal(self):
        self.assertEqual(compare(self.before, {}, self.calls),
                         [Finding(1, "search", "tool removed")])

    def test_rejects_unknown_baseline_tool(self):
        with self.assertRaisesRegex(ValueError, "baseline"):
            compare({}, self.before, self.calls)

    def test_invalid_baseline_call_invalidates_the_run(self):
        old = catalog(tool(required=["query"]))
        with self.assertRaisesRegex(ValueError, "case 2"):
            compare(old, {}, [{"name": "search", "arguments": {"query": "q"}}, *self.calls])

    def test_nested_pointer_and_escaping(self):
        rules = {"a~/b": {"type": "array", "items": {"enum": ["a"]}}}
        new = catalog(tool(properties=rules))
        cases = [{"name": "search", "arguments": {"a~/b": ["a", "b"]}}]
        self.assertEqual(compare(self.before, new, cases),
                         [Finding(1, "search", "enum", "/a~0~1b/1")])

    def test_empty_or_malformed_calls(self):
        for invalid in (None, [], [{}], [{"name": "search", "arguments": []}]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare(self.before, self.before, invalid)

    def test_rejects_partial_or_conflicting_catalogs(self):
        for invalid in ({}, {"tools": tool()["tools"] * 2},
                        {**tool(), "nextCursor": "another"}, tool(required=True)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                catalog(invalid)

    def test_refused_reference_and_unsupported_dialect(self):
        for key in ("$ref", "$dynamicRef", "$schema"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                catalog(tool(properties={"book": {key: "https://example.org/book"}}))

    def test_ambiguous_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "sample.json")
            for content in ('{"a":1,"a":2}', '[NaN]', '}{'):
                path.write_text(content)
                with self.assertRaises(ValueError):
                    read(path)

    def run_cli(self, baseline, candidate, calls):
        out, err = io.StringIO(), io.StringIO()
        argv = ["callcheck", str(baseline), str(candidate), str(calls), "--json"]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            result = main()
        return result, out.getvalue(), err.getvalue()

    def test_cli_regressions_with_no_argument_values(self):
        code, out, err = self.run_cli(EXAMPLES / "before.json", EXAMPLES / "after.json",
                                      EXAMPLES / "calls.json")
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        self.assertEqual(len(json.loads(out)["regressions"]), 2)
        self.assertNotIn("Butler", out)
        self.assertNotIn("50", out)

    def test_cli_clean_and_invalid(self):
        a, b, c = (EXAMPLES / f"{s}.json" for s in ["before", "after", "calls"])
        self.assertEqual(self.run_cli(a, a, c)[0], 0)
        code, out, err = self.run_cli(b, a, c)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("baseline", err)


if __name__ == "__main__":
    unittest.main()
