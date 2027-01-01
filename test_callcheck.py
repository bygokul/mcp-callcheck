import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from callcheck import Finding, catalog, compare, main, read

from jsonschema import Draft202012Validator

# Listed separately from callcheck.py so that dropping an entry there fails a test.
ONE = ("additionalProperties", "contains", "contentSchema", "else", "if", "items", "not",
       "propertyNames", "then", "unevaluatedItems", "unevaluatedProperties")
LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
MAPS = ("$defs", "definitions", "dependencies", "dependentSchemas", "patternProperties",
        "properties")
NOT_SCHEMAS = ("const", "dependentRequired", "enum", "exclusiveMaximum", "exclusiveMinimum",
               "format", "maxContains", "maxItems", "maxLength", "maxProperties", "maximum",
               "minContains", "minItems", "minLength", "minProperties", "minimum",
               "multipleOf", "pattern", "required", "type", "uniqueItems")

# These references resolve nowhere, so following one raises without using the network.
MARKERS = ({"$ref": "#/missing"}, {"$dynamicRef": "#missing"},
           {"$schema": "http://json-schema.org/draft-07/schema#"})
REFUSED = "expand schema references|expected JSON Schema 2020-12"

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

    def test_refuses_markers_at_every_schema_position(self):
        for bad in MARKERS:
            for rules in (bad,
                          *({key: bad} for key in ONE),
                          *({key: [True, bad]} for key in LISTS),
                          *({key: {"x": bad}} for key in MAPS),
                          {"properties": {"x": {"items": {"anyOf": [{"not": bad}]}}}}):
                with self.subTest(rules=rules), self.assertRaisesRegex(ValueError, REFUSED):
                    catalog(tool(**rules))

    def test_property_named_after_a_literal_keyword_is_still_a_schema(self):
        for bad in MARKERS:
            for name in ("const", "enum", "default", "examples", "$ref", "$dynamicRef", "$schema"):
                with self.subTest(name=name, bad=bad), \
                        self.assertRaisesRegex(ValueError, REFUSED):
                    catalog(tool(properties={name: bad}))

    def test_accepts_markers_in_literals_and_unknown_keywords(self):
        for marker in MARKERS:
            # The second form looks like a schema but is still data.
            for data in (marker, {"properties": {"x": marker}, "allOf": [marker]}):
                calls = [{"name": "search", "arguments": {"book": data}}]
                for rules in ({"const": data}, {"enum": [data]}, {"default": data},
                              {"examples": [data]}, {"x-note": data}):
                    with self.subTest(rules=rules):
                        new = catalog(tool(properties={"book": rules}))
                        self.assertEqual(compare(self.before, new, calls), [])

    def test_literal_in_additional_properties_with_unevaluated_check(self):
        data = {"$ref": "#/missing"}
        new = catalog(tool(additionalProperties={"const": data}, unevaluatedProperties=False))
        calls = [{"name": "search", "arguments": {name: data}} for name in ("const", "book")]
        self.assertEqual(compare(self.before, new, calls), [])

    def test_accepts_markers_as_names(self):
        for name in ("$ref", "$dynamicRef", "$schema"):
            for rules in (*({key: {name: True}} for key in MAPS),
                          {"dependentRequired": {name: ["id"]}}):
                with self.subTest(rules=rules):
                    catalog(tool(**rules))
            new = catalog(tool(properties={name: {"type": "string"}}))
            calls = [{"name": "search", "arguments": {name: value}} for value in ("a", 1)]
            self.assertEqual(compare(self.before, new, calls),
                             [Finding(2, "search", "type", f"/{name}")])

    def test_boolean_schemas_and_explicit_dialect(self):
        new = catalog(tool(**{"$schema": "https://json-schema.org/draft/2020-12/schema"},
                           additionalProperties=False, allOf=[True],
                           properties={"book": True}))
        calls = [{"name": "search", "arguments": {"book": 1}}]
        self.assertEqual(compare(self.before, new, calls), [])

    def test_reference_in_a_malformed_container_is_an_invalid_schema(self):
        bad = {"$ref": "#/missing"}
        for rules in ({"items": [bad]}, {"allOf": {"x": bad}}, {"properties": [bad]}):
            with self.subTest(rules=rules), \
                    self.assertRaisesRegex(ValueError, "invalid inputSchema"):
                catalog(tool(**rules))

    def test_cli_separates_literals_from_references_without_leaking_values(self):
        sent, other = {"$ref": "saved-argument"}, {"$ref": "schema-text"}
        calls = [{"name": "search", "arguments": {"book": sent}}]
        for expected, rules in ((0, {"const": sent}), (1, {"const": other}), (2, other)):
            for as_json in (True, False):
                with self.subTest(expected=expected, as_json=as_json):
                    code, out, err = self.run_cases(
                        tool(), tool(properties={"book": rules}), calls, as_json=as_json)
                    self.assertEqual(code, expected)
                    self.assertNotIn("saved-argument", out + err)
                    self.assertNotIn("schema-text", out + err)
                    if expected == 2:
                        self.assertEqual(out, "")
                        self.assertIn("expand schema references", err)

    def test_every_evaluated_keyword_is_classified(self):
        known = {"$ref", "$dynamicRef", *ONE, *LISTS, *MAPS, *NOT_SCHEMAS}
        self.assertEqual(set(Draft202012Validator.VALIDATORS) - known, set())

    def test_ambiguous_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "sample.json")
            for content in ('{"a":1,"a":2}', '[NaN]', '}{'):
                path.write_text(content)
                with self.assertRaises(ValueError):
                    read(path)

    def test_exponent_overflow_is_inconclusive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "calls.json")
            catalog_path = EXAMPLES / "before.json"
            for number in ("1e400", "-1e400", "Infinity", "-Infinity"):
                with self.subTest(number=number):
                    path.write_text('[{"name":"list_genres","arguments":{"n":' + number + '}}]')
                    code, out, err = self.run_cli(catalog_path, catalog_path, path)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("cannot read", err)
            path.write_text("[1e308, -2.5e-3, 42, 1e-400]")
            self.assertEqual(read(path), [1e308, -0.0025, 42, 0.0])

    def run_cli(self, baseline, candidate, calls, *, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        argv = ["callcheck", str(baseline), str(candidate), str(calls)]
        if as_json:
            argv.append("--json")
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            result = main()
        return result, out.getvalue(), err.getvalue()

    def run_cases(self, before, after, calls, **options):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder, key) for key in ("before", "after", "calls")]
            for path, data in zip(paths, (before, after, calls)):
                path.write_text(json.dumps(data), encoding="utf-8")
            return self.run_cli(*paths, **options)

    def test_missing_call_is_a_gap_even_when_the_tool_disappears(self):
        args = [EXAMPLES / f"{key}.json" for key in ("before", "after", "partial")]
        code, out, err = self.run_cli(*args)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"checked": 2, "regressions": [],
                                           "uncovered": ["list_genres"]})
        code, out, err = self.run_cli(*args, as_json=False)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), ['No saved calls for ["list_genres"]',
                                            "2 calls checked, 0 regressions"])

    def test_coverage_counts_tool_names_even_when_calls_fail(self):
        def tools(*names):
            return {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in names]}

        before = tools("z", "search", "a")
        after = tools("a", "new")
        code, out, err = self.run_cases(before, after, self.calls * 2)
        report = json.loads(out)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(report["uncovered"], ["a", "z"])
        self.assertEqual(report["checked"], 2)
        self.assertEqual([r["case"] for r in report["regressions"]], [1, 2])

    def test_full_coverage_keeps_existing_text_output(self):
        code, out, err = self.run_cases(tool(), tool(), self.calls * 2, as_json=False)
        self.assertEqual((code, out, err), (0, "2 calls checked, 0 regressions\n", ""))
        _, out, _ = self.run_cases(tool(), tool(), self.calls)
        self.assertEqual(json.loads(out)["uncovered"], [])

    def test_invalid_call_suppresses_partial_text_report(self):
        calls = self.calls + [{"name": "unknown"}]
        code, out, err = self.run_cases(tool(), {"tools": []}, calls, as_json=False)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("case 2", err)

    def test_unreadable_filename_keeps_error_on_one_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "bad\nname.json")
            code, out, err = self.run_cli(path, path, path)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(err.splitlines()), 1)
        self.assertIn(json.dumps(path.name), err)

    def test_unusual_names_and_paths_cannot_add_report_lines(self):
        strange = "tool\n\x1b\ud800"
        before = tool()
        before["tools"].append({"name": strange, "inputSchema": {"type": "object"}})
        key = "key\n\x1b\ud800"
        after = tool(properties={key: {"type": "integer"}})
        calls = [{"name": "search", "arguments": {key: "hidden-value"}}]
        for called in (False, True):
            cases = calls + ([{"name": strange}] if called else [])
            code, out, err = self.run_cases(before, after, cases, as_json=False)
            self.assertEqual((code, err), (1, ""))
            self.assertEqual(len(out.splitlines()), 3)
            self.assertIn(json.dumps(strange), out)
            self.assertIn(json.dumps("/" + key), out)
            self.assertNotIn("hidden-value", out)
            self.assertNotIn("\x1b", out)
            out.encode("utf-8")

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
