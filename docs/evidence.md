# Evidence, audits, and witnesses

Context Cloud can keep answers from other static analyzers beside its own call graph and can explain why any single call is certain or unknown.

## How multi-engine evidence works

Context Cloud always keeps its own verdict on every call edge (`semantic`, `heuristic`, or `unknown`). Another analyzer never upgrades an unknown or heuristic call.

A call is marked **contested** in one situation only. Context Cloud marks the call `semantic` (certain) and another engine names a different definite target inside the repository. An engine that returns `none`, returns multiple `candidates`, names a target outside the repository, or is unavailable never contests a call.

Each engine stores its answers separately in the `edge_evidence` table, keyed by `(file, tier, line, col, engine)` together with the content hash of the file it read. Contests are derived on read, never stored on the edge itself, so they stay consistent with the current file contents. When a file is reindexed or removed, its old evidence rows are dropped automatically. If an engine fails or is missing, nothing is recorded and no call is counted as agreed.

## The `audit` command

`contextcloud audit` runs `scip-python` as a batch cross check on the saved files of a repository.

```sh
contextcloud audit <repo> [index.sqlite] [--scip-python PATH] [--json]
```

The command performs six steps.

1. Locate the `scip-python` binary from `--scip-python`, `$SCIP_PYTHON`, or `~/.local/share/contextcloud-tools/scip-python/node_modules/.bin/scip-python` and check its version.
2. Bring the SQLite index up to date by indexing changed, added, or deleted files (or doing a full index if the file is new).
3. Write a temporary snapshot of the saved tier together with root import configs (`pyproject.toml`, `pyrightconfig.json`, `setup.cfg`) so the repository on disk is never modified.
4. Run `scip-python` on the snapshot, map its call edges to the index's symbols, and replace previous `scip-python` rows in `edge_evidence`.
5. Record any call that became contested or uncontested in the edit log.
6. Print a summary of sites answered, sites agreed, and every contested call with Context Cloud's reasons and the file and line to trace.

| exit status | meaning |
| --- | --- |
| `0` | nothing is contested |
| `3` | one or more calls are contested (advisory, not a code error) |
| `2` | `scip-python` is missing or failed, and nothing was recorded |

Because a contest is advisory, CI jobs typically treat exit status 3 as a warning rather than a build failure.

```sh
contextcloud audit . .contextcloud/index.sqlite --json > audit.json || [ $? -eq 3 ]
```

## Optional live Pyrefly evidence

Pyrefly evidence is off by default. Set `CONTEXTCLOUD_EVIDENCE=pyrefly` (or pass `evidence=["pyrefly"]` to `Indexer`) to record Pyrefly answers during indexing and live buffer resolution.

Pyrefly runs after Context Cloud resolves a file during a saved sync and during buffer resolution after a typing pause. It never runs during the fast syntax stage of the LSP proxy. When inspecting an unsaved buffer, the proxy shows Pyrefly the buffer text and drops it immediately afterward so saved tier queries never see unsaved edits.

## Optional model audit

An optional model audit asks a configured OpenAI compatible endpoint to trace each contested call and record a reading beside the contest. It is off by default and never changes a call's certainty, contest status, or audit exit code.

```sh
contextcloud audit <repo> [index.sqlite] --model-audit --model-endpoint URL --model NAME [--model-again]
```

You can also configure it through environment variables.

| variable | purpose |
| --- | --- |
| `CONTEXTCLOUD_MODEL_AUDIT` | base URL of an OpenAI compatible endpoint (set to `off` to disable) |
| `CONTEXTCLOUD_MODEL_AUDIT_MODEL` | model name at that endpoint |
| `CONTEXTCLOUD_MODEL_AUDIT_KEY` | optional bearer token |
| `CONTEXTCLOUD_MODEL_AUDIT_TIMEOUT` | request timeout in seconds (default 300) |

The client contacts only the configured HTTP or HTTPS endpoint, ignores environment proxies, follows no redirects, and never retries. Each site receives one prompt containing the call site, surrounding code, candidate definitions, both engines' answers, and the rules Context Cloud verified.

Every verdict is stored in `model_evidence` with `"proof": false` and one of four values (`context_cloud`, `other`, `neither`, or `cannot_tell`). Quoted lines are checked against the source files, and any malformed response or unverified quote is recorded as `cannot_tell`. A fresh verdict for the same contest and unchanged input files is reused unless `--model-again` is passed.

## Where contested calls appear

- `contextcloud audit` prints each contested call, both answers, Context Cloud's reasons, and any model reading.
- MCP tools `contested` and `where` return contested calls with `engines`, `context_cloud`, `trace`, `note`, and `model`.
- MCP tool `model_audit` reads recorded model readings or runs the model pass when configured.
- Context packs (`context` tool) mark contested edges and include them without truncating for budget.
- The edit log records `contested` and `uncontested` events when a call's contest status changes.

## Witnesses

A witness explains why a single call is certain or why it was downgraded. Ask for one from the CLI or over MCP.

```sh
contextcloud why <file:line[:col]> [--long] [--json]
```

For a certain call, the witness lists every certification rule that applies to that call. Each assumption carries three parts.

- The rule name and plain claim.
- The concrete evidence that holds today, with counts and `file:line` locations from the index.
- What kind of change would break the assumption.

For a likely or unknown call, the witness names the rule that downgraded it and prints the rule's note. Witnesses are computed on read from the index tables and nothing extra is stored in SQLite. Certification runs against the call during witness generation so the witness cannot disagree with the index.

| rule | what the witness checks |
| --- | --- |
| `rebound` | single definition and consistent bindings of the target name |
| `patched` | no assignment, deletion, or patch of the target or computed attribute write on its module or class |
| `unbound` | star imports in the calling module |
| `returned` | decorators and factories along the target path |
| `overridable` | subclasses and MRO entries checked for overriding bindings |
| `parameter` | callee is not an unbound parameter |
| `descriptor` | call reaches the function rather than descriptor machinery |
| `loaded` | callee does not flow from dynamically loaded code |
| `protocol` | callee is not a `typing.Protocol` method |
| `interface` | callee is not an abstract interface stub from `typing`, `collections.abc`, or `io` |
| `compiled` | target is not a compiled stub that may resolve to a Python twin |
| `synthetic` | target is not a bundled synthetic stub |
| `declared` | receiver type is not an ambiguous `Union` or `Optional` |
| `shadowed` | no workspace module shares the top level name of an outside module |
| `stale` | recorded distribution version matches the environment |

Pass `witness=True` to the MCP `context` tool to attach a short `rests on` line to each certain caller and callee.

## Counter witnesses

A counter witness names the smallest single change to the known semantic world that would break a certain call. It is available through the MCP `counter_witness` tool and the Python API `contextcloud.witness.counter_witness`.

Each counter witness reports the invalidating change, what holds today, alternative changes in order, and whether the change would be `indexed` (an edit to workspace code) or `outside` (such as a monkey patch or an external subclass). Changes are ranked in a fixed order.

1. `override_existing` adds a method on an existing workspace subclass.
2. `override_new` adds a new subclass overriding the method.
3. `second_definition` adds a second definition of the function or class in its file.
4. `patch` assigns, deletes, or patches the target attribute from another module.
5. `shadow` adds a workspace module with the top level name of an outside module.

Calls that are not certain, or calls whose assumptions have no single textual edit (such as calls to preloaded builtins or nested functions), have no counter witness.

## Limits

- Batch `audit` and `model_audit` inspect the saved tier only.
- Live Pyrefly buffer checks inspect one unsaved buffer at a time against the saved text of other files.
- Stale evidence rows remain ignored by hash check until the next reindex or audit refreshes them.
- A counter witness describes a single assumption edit and does not model multi step refactorings or environment upgrades.
