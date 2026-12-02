# Value flow

Static call graphs resolve calls that name a function directly, such as `charge(amount)`. Python programs also call functions passed as values, stored on `self`, kept in a dict or list, or wrapped in `functools.partial`. Value flow tracks which project functions can arrive at those call sites, assigns a certainty verdict, and produces a step by step witness for each target.

## What value flow answers

For every call through a value (`fn()`, `self.cb()`, `handlers["pay"]()`, `make()()`), value flow computes three things.

- The set of project functions that can arrive at the callee.
- A certainty verdict (`certain`, `likely`, or `unknown`), plus a reason when not certain.
- A witness for each target, listing each flow step with its file and line from source to call.

Value flow is additive. It never modifies the `edges`, `symbols`, or `flows` tables produced by the call graph. Direct calls that the call graph already certified keep their call graph answers.

## Sources and flows

Value flow extracts base facts from each file using Python's `ast` module and solves them across the repository together with certified call edges, decorators, and class inheritance.

| category | what is tracked |
| --- | --- |
| sources | function references, methods read through a class, bound methods (`self.m` including subclass overrides), lambdas, nested functions, `functools.partial`, and functions returned by resolved project decorators or transparent decorators (`staticmethod`, `classmethod`, `functools.wraps`, `contextlib.contextmanager`) |
| direct flows | arguments to parameters at certified calls and resolved value calls, local and module assignments, imports, function returns, parameter defaults, closure captures (including `nonlocal`), and `self` attribute stores and loads |
| containers | lists, tuples, sets, dicts, comprehensions, `*args`, `**kwargs`, constant key reads and writes, `append`, `extend`, `add`, `insert`, `update`, `setdefault`, `+=`, iteration, unpacking, star spreads, `.get`, `.pop`, `.values`, `.keys`, `.items`, and `executor.submit` futures |
| mock patches | `unittest.mock.patch` and `patch.object` forms recognized by syntax, distinguishing silent mocks and `patch(name, new)` replacements from general patches |

## Certainty and reasons

A path is never more certain than its weakest edge. Each target carries the lowest certainty along its witness chain, and the call site carries the lowest certainty of its targets.

- **certain** means every value that can arrive starts at a visible project source, passes only through certified edges, and never crosses an escape. An empty target set is never certain.
- **likely** means the only gap is a container read at a constant key that has more than one store.
- **unknown** means the analysis could not bound every value that may arrive. Any targets seen arriving are still listed as candidates.

| reason | meaning |
| --- | --- |
| `outside_code` | a value comes from or was handed to code outside the project |
| `computed_attribute` | `getattr` or `setattr` with a computed name may read or replace the value |
| `unpacking` | the value passes through `*args` or `**kwargs` that could not be bound |
| `computed_index` | the value is read from a container at a non constant index with unseen stores |
| `rebound_global` | a module name or attribute holding the value is reassigned elsewhere |
| `eval_exec` | `eval`, `exec`, `locals()`, `vars()`, or `globals()` in scope may change bindings |
| `uncertified_edge` | the value arrives through a call the index could not certify |
| `attribute_elsewhere` | an attribute of `self` is also written from outside its class |
| `class_value` | a class or instance may be called, running its constructor or `__call__` |
| `not_followed` | the value flows through a construct the analysis does not follow |
| `container_stores` | a container constant index has more than one store (`likely`) |

## What certain means

Value flow is flow insensitive. A `certain` target set is a sound upper bound under the analysis assumptions, meaning no other project function can arrive at that call site.

A function's parameters are treated as complete only when every way the function can be called is visible. If a function or object escapes to outside code, is stored in a container that escapes, is named by an uncertified call, has an outside base class, or is a special dunder method invoked by Python itself, its callers are treated as incomplete.

Containers follow the same discipline. When a container is passed to outside code or stored where unfollowed code can read it, everything inside the container escapes with it and calls on its elements become unknown. Calling a non callable builtin value runs no function.

The assumptions match the call graph assumptions in [README.md](README.md). The indexed files match what runs, no outside code patches what the code reads, and the Python environment matches the recorded environment. In addition, a computed `setattr` on an unplaced object outside a module, class, or `self` is assumed not to inject a project function read by a value call, and objects are assumed not to be instantiated dynamically by name through `pickle`, `import_module`, or `gc`.

## How it is stored and queried

Value flow runs automatically at the end of every saved index sync and buffer resolution. Base facts and derived results are stored as relational tables in the SQLite index (`value_calls`, `vf_values`, `vf_gaps`, `vf_call_targets`, and `vf_reached_escape`).

The solver runs round based fixed point propagation in SQLite by default so answers do not depend on statement or hash order.

| environment variable | effect |
| --- | --- |
| `CONTEXTCLOUD_VALUEFLOW=0` | disable value flow during indexing |
| `CONTEXTCLOUD_VALUEFLOW=python` | run the same round solver over Python dictionaries |
| `CONTEXTCLOUD_ENGINE=duckdb` | run the SQL round solver in DuckDB when installed |

Value flow answers appear automatically in the public CLI and MCP tools.

- `contextcloud calls <function>` includes value call edges beside direct calls.
- `contextcloud reaches <function> --protected ...` follows both call graph edges and value flow edges, using the weakest edge on the path.
- `contextcloud why <file:line>` prints the value flow witness when a call is answered by value flow.
- `contextcloud unknowns` counts and groups unknown value calls alongside call graph unknowns.
- MCP tools `reaches`, `on_path`, and `witness` read the same derived tables from a resident in memory graph.
- Python callers can query `contextcloud.valueflow.ValueFlow(db)` with `site`, `value_calls`, `path`, and `on_path`.

## Limits

- Holders that accumulate more than 100 distinct values are capped and marked as overflowed so calls reading them stay unknown.
- A file using syntax that the current Python interpreter cannot parse is skipped and listed in the `value_flow:saved` metadata entry rather than guessed.
- A repository that uses computed `getattr` on unplaced objects forces method attributes to escape, which reduces the share of certain value calls.
- Disabling value flow (`CONTEXTCLOUD_VALUEFLOW=0`) skips the whole repository solve during large saves when you need faster saves without value flow answers.
