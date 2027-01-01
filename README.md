# MCP Callcheck

A tool still exists. Its name hasn't changed. But someone lowered the maximum number of results from 100 to 25. Which callers will notice?

Callcheck takes two snapshots of an MCP tool catalog and replays saved argument sets against their input schemas. It never starts a server or invokes a tool.

## Try a breaking change

Use Python 3.10+ in a fresh environment. Install the requirements even when upgrading. With `jsonschema` 4.23.0, a valid argument covered by `additionalProperties` can be incorrectly rejected by `unevaluatedProperties`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python callcheck.py examples/before.json examples/after.json examples/calls.json
```

The demo intentionally exits with status 1.

```text
case 2  find_books  /limit  maximum
case 3  list_genres  (root)  tool removed
3 calls checked, 2 regressions
```

The first request for five books still works. The second asks for 50 and now fails the maximum rule. The third calls a tool that's gone.

For a clean run, compare the old catalog with itself.

```sh
python callcheck.py examples/before.json examples/before.json examples/calls.json --json
python -m unittest -v
```

## Which tools did the calls miss?

Try the same catalogs with two searches and no calls to `list_genres`.

```sh
python callcheck.py examples/before.json examples/after.json examples/partial.json
```

```text
No saved calls for ["list_genres"]
2 calls checked, 0 regressions
```

Both searches pass, so the command exits 0. The candidate dropped `list_genres`, but neither search exercises it. Add a saved call for that tool to turn the gap into a failing check.

The JSON field `uncovered` lists baseline tools with no saved calls, sorted by name. One valid baseline call covers a tool, even if the candidate rejects it. Other argument combinations can still fail. When every tool has a call, `uncovered` is `[]` and the text warning disappears.

## Input

The first two files contain the result object from `tools/list`, with a single complete `tools` array. Combine paginated results first. The third file contains an array of `tools/call` parameter objects. Omitted arguments default to an empty object. Use synthetic cases that cover boundaries and optional fields.

```json
[
  {"name": "find_books", "arguments": {"author": "Octavia Butler", "limit": 50}},
  {"name": "list_genres"}
]
```

## Use it in a check

| Exit | Meaning |
| --- | --- |
| 0 | Every saved call is accepted by both catalogs. |
| 1 | At least one previously valid call fails on the candidate. |
| 2 | The inputs cannot support the comparison. Check stderr. |

A bad baseline makes the whole run inconclusive. Counting it as a regression would blame a new release for an old problem. Each failing case gets one reason, a one-based case number and a JSON Pointer to the affected part of the arguments. An empty pointer means the root.

## Limits

- Fractions and exponents use Python floats. Values that overflow to infinity make the entire input inconclusive (exit 2). Rounding can make distinct numbers equal, and very small values such as `1e-400` round to zero. Avoid relying on exact decimal comparisons.
- Coverage depends on the calls you supply. Passing ten cases says nothing about an eleventh.
- The check covers input shape. It cannot detect changes to results, permissions, side effects or the meaning of an argument.
- Use trusted, self-contained JSON Schema 2020-12 documents. `$ref` and `$dynamicRef` at schema positions are rejected, including local references. Literal data and property names that look like keywords are not references. Unknown keywords are ignored. Format annotations are not enforced.
- Reports include tool names and paths. Keep real credentials, sensitive keys and production payloads out of fixtures.
