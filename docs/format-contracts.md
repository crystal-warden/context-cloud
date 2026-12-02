# Format contracts

Cross language format contracts check whether C `printf` producers and Python `str.split()` readers agree on whitespace separated text lines, and report when two producers of the same line format disagree on a column.

## Running the check

```sh
contextcloud formats <repo> [index.sqlite] [--clang PATH] [--declared formats.toml] [--json]
```

| option | meaning |
| --- | --- |
| `--clang PATH` | path to the clang binary (default `$CONTEXTCLOUD_CLANG`, else `clang` on `PATH`) |
| `--declared PATH` | path to a `formats.toml` file (default `<repo>/formats.toml` when present) |
| `--json` | print the full report as one JSON object (see [docs/cli-json.md](cli-json.md)) |

| exit status | meaning |
| --- | --- |
| `0` | no unaccepted disagreements found |
| `3` | one or more disagreements found (advisory) |
| `2` | clang is unavailable or no fixed arity C lines were found |

Clang is optional. If clang is missing, nothing about C is recorded and the command exits with status 2. Every recorded C row stores the clang version that produced it.

## How C producers are extracted

Context Cloud runs `clang -Xclang -ast-dump=json` on each C file to inspect calls to the `printf` family (`printf`, `fprintf`, `dprintf`, `sprintf`, `snprintf`, and their `v` forms) and records `scanf` family calls as reading sites.

Compiler flags are discovered in three steps.

1. The repository's `compile_commands.json`, when it contains an entry for the file.
2. A build command comment inside the C file itself, reading `-I`, `-D`, `-U`, and `-std` flags only.
3. Fallback flags `-I <repo>` and `-I <file directory>`.

For each call, Context Cloud records the stream, the format string literal, and every conversion specifier with its token position, type class (`signed`, `unsigned`, `float`, `char`, `text`, `pointer`), width class, clang argument type, and argument shape (`plain`, `field`, `cast`, `literal`, `conditional_literal`, or `other`).

Fixed arity lines are lines whose format string ends in `\n`, whose tokens are numeric conversions (optionally led by a literal tag word such as `counters`), and that are not printed piece by piece inside a loop.

| certainty | when it applies |
| --- | --- |
| `confirmed` | single string literal format, every conversion understood, argument count matches, and the file parsed cleanly |
| `candidate` | varargs forward, unfamiliar conversion, argument count mismatch, or part of a line printed in a loop |
| `unknown` | file failed to parse, format is not a literal, or the call appeared only in a lexical fallback scan |

A lexical fallback scan finds `printf` family calls (including file local macros expanding to them) inside inactive preprocessor branches or files that fail to parse, recording them as `unknown` with the reason so sites are not silently missed.

## How Python readers are extracted

Python files are parsed with the standard library `ast` module. Every `str.split()` call with no separator argument is a reader site.

- A `NamedTuple` or `dataclass` constructor call with no defaults in the same file is `confirmed` with exact arity, field names, and conversions. A class imported from another file or carrying defaults is `candidate`.
- Tuple unpacking of `n` names is `confirmed` with arity `n`.
- Subscript indexing such as `parts[2]` or `line.split()[1:]` is `candidate` with a lower bound, tightened to exact arity when guarded by a `len(parts) == n` check.
- Any other flow of split parts is recorded as `unknown`.

Leading word selection is extracted from `startswith`, slice checks, `parts[0]` comparisons, membership tests, regexes anchored at line start, early exit guards (`if not ...: continue` / `break` / `return` / `raise`), boolean combinations via De Morgan reduction, and multi branch `if` / `elif` / `else` dispatch after a single split.

For record classes constructed from a split line, field reads are also tracked across the workspace along with the enclosing guard conditions (through one local assignment and one call hop) so disagreement reports can show how readers guard the disputed column.

## Linking producers and readers

Producers and readers can be linked in two ways.

### Declared links (`formats.toml`)

Place a `formats.toml` file at the repository root (or pass `--declared PATH`) to declare formats explicitly.

```toml
[[format]]
id = "decision-line/1"
statement = "one line per frame: outcome reason edge cause emitted"
producers = ["src/loader.c::run", "src/batch.c::main"]
consumers = ["python/reader.py::_parse"]

[format.fields.edge]
position = 3
meaningful_when = "emitted != 0"
sentinel = -1
```

Each producer and consumer entry uses `relative/path::function`. When every named site resolves to a single matching site in that function, the links are `declared` and `confirmed`. If any named site fails to resolve, the link is marked `unknown` with the reason so stale declarations do not hide drift.

You can also mark an intentional difference as accepted by adding `divergent = true` and a `reason` under `[format.fields.<name>]`. Accepted divergences are still reported in the output but no longer trigger exit status 3.

### Inferred links

When no `formats.toml` declares a format, Context Cloud infers links between fixed arity C producers and Python readers using observable signs.

- `arity` matches the producer's token count (or satisfies a lower bound reader).
- `conversions` checks that every Python conversion accepts the corresponding C conversion specifier.
- `names` matches the reader's field names in order in a comment near the producer or in the file header.
- `source` matches a path literal naming the C file in the Python module.
- `invocation` matches compiling that C file or running a binary named after it.

If the Python module compiles the C file with `-D` or `-U` flags that disable the print statement or leave its static function unreachable, the link is marked `unknown` with that reason.

Arity and conversions alone remain `unknown`. Adding at least one stronger sign (`names`, `source`, or `invocation`) makes the link `candidate`. An inferred link is never `confirmed`.

## Grouping and column comparisons

Producers are grouped into one format when they share a declaration, share a reader with exact arity, or share identical format literals and a naming comment. A lower bound reader links to producers without grouping them together.

Within each group, every column is compared across all producers.

| outcome | meaning |
| --- | --- |
| `equal` | type class, width class, and sentinel shape match |
| `differ_boundable` | type class, width class, or printed literal differs directly |
| `differ_unboundable` | one producer prints a conditional sentinel literal under a condition while another prints an unconditional expression |

When a group has only one producer, the report says so and makes no comparison.

## Limits

- Only C producers (`printf` family) and Python whitespace split readers are checked. Python producers, C `scanf` consumers, and binary formats are not compared.
- No C data flow is tracked. When one producer prints a struct field unconditionally and another prints a conditional sentinel, the report states that whether the field holds the sentinel depends on code the check did not follow.
- Reader selection does not follow helper functions called with `parts`, `match` statements, dict dispatch tables, `while` loop conditions, or runtime built regexes.
- Apple clang's `-ast-dump=json` output is marked unverified when detected.
