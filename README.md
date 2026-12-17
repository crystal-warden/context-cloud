# Context Cloud

Context Cloud reads a Python repository and classifies every call. Each call is marked **certain**, **likely**, or **unknown**, with a plain reason for every unknown. On top of those answers it checks whether one function can reach another and shows the evidence behind any single call. Everything runs locally with no remote service.

Start with [QUICKSTART.md](QUICKSTART.md) for a walkthrough on PyJWT from install to Claude Code.

## What it answers

- **What does this call run?** Certain, likely, or unknown, and for every unknown the rule that stopped it (`contextcloud calls`, `contextcloud unknowns`).
- **Can this function reach that one?** You name a protected set of functions and ask. The answer is `no`, `certain`, `likely`, or `unknown`, along with the path and the weakest call on it (`contextcloud reaches`). Calls through a value such as `fn()`, a stored callback, or `handlers[key]()` are followed by value flow ([docs/value-flow.md](docs/value-flow.md)).
- **Why is this call certain?** The assumptions it rests on, the evidence that holds today, and the edit that would break it (`contextcloud why`, [docs/evidence.md](docs/evidence.md)).
- **What changed?** An edit log records each save and unsaved buffer as a diff of symbols and edges. When a change moves a call between certain and unknown, the log records the cause.
- **Does another static analyzer disagree?** The batch audit runs `scip-python` against a snapshot of the saved files and reports any certain call where the two engines name different targets (`contextcloud audit`, [docs/evidence.md](docs/evidence.md)). Optional live Pyrefly evidence and optional model readings work beside it without changing the verdict.
- **Do C producers and Python readers agree on a text line format?** Cross language format contracts extract C `printf` sites with clang and Python `split()` readers with `ast`, link them by declaration or inference, and report column disagreements (`contextcloud formats`, [docs/format-contracts.md](docs/format-contracts.md)).

## What certainty means

Every call goes through two separate steps. Resolution asks Jedi what the call names. Certification applies rules over the whole repository to decide whether that target can be trusted, and records why not when it cannot.

A call is **certain** when no certification rule finds a way for it to run a different target under three stated assumptions. The code matches what was indexed. No code outside the index patches what the call reads. The Python environment matches the one recorded in the index.

A call is **likely** when the target is inferred from a declaration or candidate set rather than confirmed. A call is **unknown** when the index cannot confirm a target. Unknown is a valid answer. Context Cloud never upgrades an unknown call by guessing or by trusting another engine.

## What it does not do

- Python is the main language, with optional C extraction only for `contextcloud formats`.
- It does not decide which functions are protected. You supply that list, and a `no` answer is only as complete as the list you provide.
- A `no` reachability answer covers only calls the index could follow. Unknown calls inside reachable functions are counted beside it because they may hide a path.
- It reads your code against one recorded Python environment. Packages missing from that environment leave calls into them unresolved.
- It does not execute your code. Behaviour decided at run time, such as `eval`, dynamic imports, or values from outside code, stays unknown unless a rule shows it cannot affect the call.
- Optional engines and language models provide advisory evidence beside Context Cloud and never change a call's certainty.

## Install

Context Cloud requires Python 3.11 or newer. Install from a checkout with `pip` or `uv`.

```sh
pip install -e ".[mcp]"
```

Or with `uv` in a virtual environment.

```sh
uv venv -p 3.12 .venv
VIRTUAL_ENV=.venv uv pip install -e ".[mcp]"
```

The `[mcp]` extra installs the MCP library needed for `contextcloud serve-mcp`. The `[test]` extra installs `pytest` and `hypothesis`. Without installing, `python -m contextcloud.cli <command>` runs the same commands from a checkout.

## Commands

| command | what it does |
| --- | --- |
| `contextcloud index <repo> [--python PATH]` | build or refresh the SQLite index of a repository |
| `contextcloud status` | show what is indexed, its size, and when it was updated |
| `contextcloud calls <function>` | list callers and callees, each certain, likely, or unknown |
| `contextcloud reaches <function> --protected ...` | check whether a function reaches a protected set |
| `contextcloud between <A> <B>` | list the calls and imports that cross between two modules or packages, each certain, likely, or unknown |
| `contextcloud outline <module\|package\|file>` | list the symbols it defines, by file and line |
| `contextcloud why <file:line>` | show the witness for one call |
| `contextcloud unknowns [--top N]` | group unknown calls by reason with examples |
| `contextcloud audit <repo> [index.sqlite]` | record `scip-python` answers as evidence and report contested calls |
| `contextcloud formats <repo> [index.sqlite]` | check C producers and Python readers of fixed arity text lines |
| `contextcloud serve-mcp` | run the MCP server over stdio |

The default index path is `./.contextcloud/index.sqlite`. Pass `--index PATH` or set `CONTEXTCLOUD_INDEX` to use another path. Add `--long` for full dotted names, columns, and complete witnesses. Add `--json` for machine readable output documented in [docs/cli-json.md](docs/cli-json.md).

Only `index` writes the index file. Every command that reads it (`status`, `calls`, `reaches`, `contracts`, `between`, `outline`, `why` and `unknowns`) leaves its bytes, size and modified time as they were and creates no `-wal` or `-shm` beside it, so the file may sit on a read only mount. An index made by an older version is brought up to date in a copy in memory, never in the file.

## Editor live path

An optional LSP proxy sits between an editor and any Python language server to keep the working tier current from unsaved buffers.

```sh
python -m contextcloud.lsp_proxy --root <workspace> --index <index.sqlite> -- <language server command...>
```

The proxy copies JSON RPC messages byte for byte in both directions. Document open, change, save, and close notifications are tapped to a separate worker process so indexing never blocks the language server.

## MCP server

`contextcloud serve-mcp` exposes the index over stdio for Claude Code and other MCP clients.

```sh
contextcloud serve-mcp --index ./.contextcloud/index.sqlite
```

It serves read tools (`context`, `where`, `search`, `on_path`, `reaches`, `between`, `outline`, `witness`, `counter_witness`, `contested`, `model_audit`) and update tools (`save`, `buffer`). A resident process keeps the call graph in memory and reloads it automatically when the SQLite file changes. The read tools answer from a private copy and do not write the index. Only `save`, `buffer`, `--build` and a model audit that records verdicts open the index itself and write it.

## Documentation

- [QUICKSTART.md](QUICKSTART.md) walks through indexing, reachability, witnesses, and MCP setup.
- [docs/cli-json.md](docs/cli-json.md) documents the `--json` schemas.
- [docs/evidence.md](docs/evidence.md) explains witnesses, counter witnesses, `audit`, Pyrefly evidence, and model audits.
- [docs/value-flow.md](docs/value-flow.md) explains how calls through values are tracked and certified.
- [docs/format-contracts.md](docs/format-contracts.md) explains `contextcloud formats` and `formats.toml`.

## License

Context Cloud is licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
