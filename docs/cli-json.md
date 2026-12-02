# `--json` output of the `contextcloud` command

`index`, `status`, `calls`, `reaches`, `why`, `unknowns`, `audit`, and `formats` all accept `--json`. Each prints one JSON object on stdout and nothing else, using the same exit status as the text output. Names are always full dotted names. File paths are relative to the repository root. `line` and `col` give the 1-based line and the column of the call. `certainty` is `certain`, `likely`, or `unknown`. `reason` is one of the reason words listed by `contextcloud unknowns`, or `null` for a certain call. Error messages such as a missing index or an ambiguous name go to stderr as plain text with exit status 2 and no JSON on stdout.

The core query commands (`index`, `status`, `calls`, `reaches`, `why`, and `unknowns`) include a `"command"` field. Keys not documented here are not promised.

## calls

The object contains `function`, `callees`, and `callers`. Each entry in `callees` and `callers` has these keys.

| key | meaning |
| --- | --- |
| `name` | the full dotted name (for an unresolved call, the text of the call) |
| `certainty`, `reason` | of the weakest call to or from it |
| `resolved` | `false` for a call with no known target |
| `outside_project` | `true` for a name the index does not hold |
| `places` | list of `{file, line, col}` where the calls are |

## reaches

| key | meaning |
| --- | --- |
| `from`, `protected` | the function asked about, and the protected names |
| `certainty` | `no`, `certain`, `likely`, or `unknown` |
| `to` | the protected name the path ends at (`null` for `no`) |
| `path` | the full names along the path |
| `witness` | one entry per call on the path (`caller`, `call`, `certainty`, `by`, `file`, `line`, `col`) |
| `weakest` | the call that sets the certainty (`caller`, `call`, `file`, `line`, `col`, or `null` when certain or `no`) |
| `reason`, `reason_text` | why that call is not certain, and the sentence for it |
| `unknown_calls_in_reach`, `functions_in_reach` | for `no`, how many calls inside reachable functions are unknown, and how many functions are reachable |

## why

| key | meaning |
| --- | --- |
| `file`, `line`, `col` | the call location |
| `caller`, `call` | the full name of the calling function and the text of the call |
| `certified`, `certainty`, `reason`, `reason_text` | whether the call is certain, and if not why |
| `target` | the full name of the function it runs (certain calls only) |
| `witness` | the full witness as `contextcloud why --long` reads it, including `assumptions` (`rule`, `claim`, `evidence`, `breaks`) for certain calls |

The exit status is 0 for a certain call, 3 for a call that is not certain, and 1 when no call exists at that place.

## unknowns

| key | meaning |
| --- | --- |
| `calls` | total call sites in the index |
| `unknown` | count of unknown call sites |
| `percent` | percentage of calls that are unknown |
| `reasons` | the top `--top` reasons, each with `reason`, `count`, `reason_text`, and up to three `examples` (`file`, `line`, `col`, `caller`, `call`, `certainty`, `reason`) |
| `other_reasons`, `other_calls` | how many reasons and calls `--top` omitted |

## index and status

| command | keys |
| --- | --- |
| `index` | `repository`, `index`, `bytes`, `seconds`, `files`, `new_or_changed`, `removed`, `calls` (`total`, `certain`, `likely`, `unknown`), `shadowed` |
| `status` | `index`, `bytes`, `empty`, `repository`, `revision`, `indexed_at`, `indexed_how`, `files`, `functions`, `classes`, `calls`, `value_flow_calls`, `python` (only `command`, `index`, and `empty: true` when empty) |

## audit

| key | meaning |
| --- | --- |
| `repo`, `index`, `engine`, `binary`, `version` | target repository, index file, engine name, binary path, and version |
| `status`, `exit` | `clean` (0), `contested` (3), or `unavailable` / `failed` (2) |
| `snapshot`, `files`, `sync` | snapshot tree hash, file count, and saved sync summary |
| `sites` | site counts (`answered`, `definite`, `candidates`, `none`, `agreed`, `certain_scip_other`, `certain_scip_no_single_target`, `not_certain_scip_definite`, `unmatched_edges`) |
| `contested` | list of contested call objects matching the MCP `contested` tool |
| `edit_log`, `seconds` | certainty change events logged during the audit and timing breakdown |
| `model_audit` | present when `--model-audit` is used |

When `status` is `unavailable` or `failed`, `reason` explains the failure and `sites` and `contested` are omitted.

## formats

| key | meaning |
| --- | --- |
| `repo`, `engine`, `version` | repository path, clang path, and clang version |
| `exit`, `why` | 0 when no disagreements are found, 3 when disagreements are found, 2 when clang is missing or no fixed arity lines exist |
| `groups` | list of format groups (`producers`, `readers`, `certainty`, `origin`, `declared`, `columns`, `text`) |
| `findings` | list of column disagreements (`column`, `condition_column`, `when`, `certainty`, `outcome`, `file`, `line`, `col`, `text`, and `accepted` when declared divergent) |
| `sites`, `counts` | extracted format sites and summary counts |
