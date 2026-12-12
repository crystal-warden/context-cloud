# `--json` output of the `contextcloud` command

`index`, `status`, `calls`, `reaches`, `why`, `unknowns`, `between`, `outline`, `audit`, and `formats` all accept `--json`. Each prints one JSON object on stdout and nothing else, using the same exit status as the text output. Names are always full dotted names. File paths are relative to the repository root. `line` and `col` give the 1-based line and the column of the call (`col` is `null` when the call has no column). `certainty` is `certain`, `likely`, or `unknown`. `reason` is one of the reason words listed by `contextcloud unknowns`, or `null` for a certain call. Error messages such as a missing index or an ambiguous name go to stderr as plain text with exit status 2 and no JSON on stdout.

The core query commands (`index`, `status`, `calls`, `reaches`, `why`, `unknowns`, `between`, and `outline`) include a `"command"` field. Keys not documented here are not promised.

## calls

The object contains `function`, `callees`, and `callers`. Each entry in `callees` and `callers` has these keys.

| key | meaning |
| --- | --- |
| `name` | the full dotted name (for an unresolved call, the text of the call) |
| `certainty`, `reason` | of the weakest call to or from it |
| `resolved` | `false` for a call with no known target |
| `outside_project` | `true` for a name the index does not hold |
| `places` | list of `{file, line, col}` where the calls are (`col` is `null` when a call has no column) |

## reaches

| key | meaning |
| --- | --- |
| `from`, `protected` | the function asked about, and the protected names as the index spells them (any `.<locals>.` segment is mapped to the index spelling) |
| `certainty` | `no`, `certain`, `likely`, or `unknown` |
| `to` | the protected name the path ends at (`null` for `no`) |
| `path` | the full names along the path |
| `witness` | one entry per call on the path (`caller`, `call`, `certainty`, `by`, `file`, `line`, `col`) |
| `engines` | one entry per engine with evidence on the path, or across every call site in the reach closure when no path was found (`engine`, `verdict` of `agree`, `disagree`, or `no_answer`, and `edges` listing each disagreeing call with `caller`, `call`, `file`, `line`, `col`, `target`). An engine disagrees at a call where it names a definite different target inside the repository, or names several targets (`candidates`) of which some inside the repository are not Context Cloud's, one edge for each such target, on a found path as in a reach closure |
| `engines_agree`, `engines_disagree` | counts of engines whose verdict is `agree` or `disagree` (0 when no engine evidence) |
| `weakest` | the call that sets the certainty (`caller`, `call`, `file`, `line`, `col`, or `null` when certain or `no`) |
| `reason`, `reason_text` | why that call is not certain, or `engine_disagreement` when the closure widened at the other engines' targets reaches the protected set or reads `unknown` by any other rule, or names a target the index does not hold, and the sentence for it |
| `disagreements_absorbed`, `disagreement_edges` | for a `no` with a disagreeing engine, `true`; and what the widening at disagreements added (below) |
| `files`, `index_digest` | on every `no`, every indexed file with the sha256 it had when indexed, and one digest over them (below) |
| `widening_rules` | on every `no`, the version of the rules it was reached by (8 now), so a reader that keeps answers can refuse a `no` reached by older rules |
| `unknown_calls_in_reach`, `functions_in_reach` | for `no`, how many calls inside reachable functions are unknown, and how many functions are reachable |
| `contracts` | with `--contract FILE`, the contract's statements as this answer used them: `format` (the statement format version, 1 now), `binding` (the digest the check is bound to, below) and `statements`, one entry per statement with `statement`, `state` (`holds`, `broken` or `unchecked`), `used` (whether this answer's walk used it), `witness` (for `broken`, the `file`, `line`, `col` and `what` that breaks it) and `reason` (for `unchecked`, why, and for one that holds and is not used, why not) |

`reaches F --reverse` asks the other way. Does the protected set reach `F`, so that a protected function calls it directly or through other calls? Its output has the same keys and `"direction": "reverse"`. Its `path` and `witness` run from a protected function to `F`, and the reach closure is the protected set's. That closure is walked along every call. It also holds every implicitly run function of the index, since protected code may run them without naming them. These are every special method (every method named like `__lt__`, `__init__` and `__new__` included), which an operator, a format, a truth test, a hash, an iteration, a `with`, a descriptor, a constructor or `raise` of a class runs. They are every method named `keys`, `items`, `get`, `mro`, `send`, `throw`, `close`, `write` or `flush`, which `**`, `dict()`, `json`, a mapping pattern of `match`, a metaclass, `yield from` and `print` call by name. They are every generator function and coroutine, whose body runs when what it returned is iterated or awaited, and every function a class binds under a special name by assignment (`__iter__ = each`). They are every decorated function other than a static or class method, with its decorator, and every method of a class with a base outside the index that is not a builtin type, which the outside base's own methods may call by name (`json.JSONEncoder` calls `default`). The walk goes on from them at `unknown`, with `by` `special method` on the witness and `reason` `special_method` when one sets the answer. So a function found only through them reads `unknown`, never `certain` or `likely`. The closure is widened at each unknown call in it. An unknown call whose last name the index has (`backend.check(token)` on an untyped value) adds every function, method and class of that last name, and for an attribute the `__getattr__` and `__getattribute__` methods. A last name a module binds by `import ... as` counts too, and adds the import's target and every function of the target's last name. The walk goes on from them at `unknown`, so what those functions call is in the closure too, and a class's constructor is in it as a special method. An unknown call with no usable name (a computed `getattr`, a loop variable value flow lost), or whose name is one a value is held under, is counted `unnamed`, and one whose name nothing in the index has is counted `nothing`. Any unknown call of the closure that the index does not tie to outside code, of whichever kind, may run any function, since Python can bind a name to a function in ways the index cannot see (a computed `setattr`, an import or an assignment expression in a class body, a store through `locals()` or `globals()`, `exec`, a call of `type` with a dict). So the reverse answer is then `unknown` with `reason` `unnamed_call`, and `unnamed_at` says where the first one is. A call in the closure of outside code, whatever it is handed (a value, constants or nothing), may run any method of a value it is handed or that global state holds, or look a function up by a name in a text (`timeit`, `operator.methodcaller`, `input` reading `sys.stdin`), unless the code is known to run only implicitly run functions and the functions handed to it (a listed builtin, a method of a builtin type other than `__getattribute__` and `__getattr__`, or a listed module such as `math`, `re`, `os.path` or `json`, below). Such a call makes every reverse answer `unknown` with `reason` `outside_call`, and `outside_calls_in_reach` counts them. A reverse answer also counts the unknown calls of the closure by kind (`unknown_named`, `unknown_unnamed`, `unknown_outside` for an unnamed one tied to outside code, `unknown_nothing` for a name nothing in the index has), counts its calls resolved by value flow (`value_calls_in_reach`), and lists the last names of its unknown calls (`unknown_call_names`).

`reaches F --reverse --added` asks about a function an edit adds, which the index does not hold, and takes `F` as spelled. The answer is `unknown` when `F` is a special method, when a call in the protected set's widened closure that is not certain, or that is resolved to a method an override below its class may replace, has `F`'s last name (or its class's, for `__init__`), or when the closure holds an unnamed unknown call or an outside call as above, and `no` otherwise. The output carries `"added": true`.

Both directions walk functions handed on as values. A `match` class pattern's keyword (`case object(loud=fn)`) reads that attribute of the subject, so it counts as an attribute read. A private method (`__rank` of class `Loud`) is matched by its mangled name (`_Loud__rank`) as well as its last name, wherever a name is matched. A Name or attribute a function in the closure reads without calling it (`sorted(xs, key=self.rank)`, `register(handler)`, `return helper`) whose last name is a function or method of the index (for a class, its constructor) is taken as a call at `unknown`, read from the file's text, since outside code or a call the index cannot follow may run it. A forward walk that answers `no` along calls but whose widened closure holds a protected function answers `unknown` with `reason` `function_value`. A forward closure also holds every implicitly run function at `unknown` and walks on from them, since almost every function compares, formats, iterates or hands a value to outside code, which may run any of them. So a forward `no` means that no implicitly run function of the index reaches the protected set either. One that does makes the answer `unknown` with `reason` `special_method`, and an outside call as above in that closure makes it `unknown` with `reason` `outside_call`. The unknown calls of the whole closure are counted in `unknown_calls_in_reach`. A file of the closure that cannot be read makes the answer `unknown` with `reason` `unread_file`.

A `.pth`, `sitecustomize.py` or `usercustomize.py` anywhere in the project (outside a virtual environment or a hidden directory), which the interpreter runs at startup when its directory is a site directory, and a project module whose top level name, or last name at any depth (`app/types.py`), is a standard library module's or a listed outside module's, which an import of that name may load in its place when the program runs with that directory on the path, make every answer that would be `no` read `unknown` with `reason` `unsupported_construct` (`construct` says `startup file` or which module is shadowed).

Every node kind of the running Python's `ast` module has a rule of the walk (`WALK_RULES` in contextcloud/walkrules.py, each with what it covers). A project file that holds a node of any other kind, as a later Python may add, makes every answer that would be `no` read `unknown` with `reason` `unsupported_construct` and `construct` naming the kind.

Both directions walk what a scope runs that no call names. An import of a project module, anywhere in the closure (in a function, in a class body or at the top of a module, absolute or relative, plain, `from` or `*`), runs the top level code of that module and of each package above it the first time it is imported. The program may run with any directory on the path, so a name the statement spells may be every module whose name ends in it after a dot (`import boot` in `tools/safe.py` may be `tools.boot`), and a star import of a package may run every submodule of it. So the walk goes on from the module, whose top level calls the index records with the module as their caller, at `unknown` with `by` `module import`, and a path whose weakest edge is one reads `unknown` with `reason` `module_import`. A class statement runs the class's body where the statement is, so the scope that holds it runs the class, whose body's calls the index records with the class as their caller (`by` `class body`).

Both directions also take every function a call that looks its function up by name may run. A call of an attribute (`q.run(t)`, `shapes.run(t)`, `self.run()`) looks the name up on an object, and a bare name another module binds (`from shapes import run`) was looked up on that module. The index resolves such a call by the class the code names, but the object may be of another class (`__new__` or a metaclass's `__call__` may return one, a store into `__class__` or `__bases__` may change it, an annotation or `cast` may name a class it is not), and `sys.modules` may hold another object for a module. So each such call adds, at `unknown` with `by` `name lookup`, every function, method and class of its last name and every target of an `import ... as` of that name, and a path whose weakest edge is one reads `unknown` with `reason` `name_lookup`. Any other value bound under the name was read as a value somewhere, and so is implicitly run, or bound by reflection, which reads `dynamic_code`. A bare name defined in the caller's own module, a special method name and a protocol name add nothing, since the first is looked up in the module's own globals and the others are implicitly run.

The list of outside code known to run only implicitly run functions and the functions it is handed (`PURE_BUILTINS`, `PURE_MODULES` and `NOT_PURE` in contextcloud/implicit.py) is held by probes. A name is pure only when it is a pure builtin, a method of a builtin type of `BUILTIN_SAMPLES`, or a public function or class (or a public method of such a class) of a listed module on the running Python, not a submodule or a private name, and not in `NOT_PURE`. tests/test_pure_probes.py runs every such name against probe objects whose plain methods record a call (the probe in every position and keyword, as the object of a method, and as `sys.stdin`, `sys.stdout` and `sys.stderr`), so an entry that calls back to a value in those places cannot stay on the list. State another outside module holds is closed by the reflection allowlist, which allows no chain to a mutable value of an outside module. `input`, `pathlib`, `textwrap`, `copy`, `fractions`, `statistics`, `json.load`, `json.JSONEncoder` and `JSONDecoder`, `collections.ChainMap`, `Counter` and the `User` classes, `collections.abc`, `functools.update_wrapper` and `wraps`, `dataclasses.fields` and `replace`, `string.Formatter` and `Template`, `random.Random` and the others in `NOT_PURE` are not on it. A call the index leaves with no target but with candidates in outside code counts as a call of each candidate. Pure code handed a class of the index (other than by `isinstance`, `issubclass`, `super` or `typing.cast`) may build it and call any method of what it builds (`json.dumps(o, cls=Encoder)` calls `encode`), so that call counts as an outside call. A call of `json.dumps`, `json.dump` or `json.loads` that gives `cls`, or may through `**`, counts as one whatever names the class (`enc = Encoder; json.dumps(o, cls=enc)`). A method of a class below a builtin type whose name is a method of that type is implicitly run, since code that takes a value as that type may call it by name (`bisect.insort` calls `insert`).

The implicitly run functions also hold every def, class or module whose own code holds a lambda or a generator expression, since that code runs whenever the value is called or iterated, wherever that is. They hold every function or method read as a value, not called, anywhere in the project (module level, a class body, a function, a decorator, a default value), every one a lambda names, and every one imported in a class body or under another name. Python can bind such a value to any name the index never sees (a computed `setattr`, `globals()`, `locals()`, an assignment expression in a class body, a dict handed to `type`), a special method among them, and the language then runs it. Reflection reaches a function without its name, and code run from a string binds names the index never sees. A project file reads as free of reflection only by an allowlist (`reflection` in contextcloud/walkrules.py). Every builtin name it reads but `exec`, `eval`, `compile`, `__import__`, `globals`, `locals`, `vars`, `dir`, `breakpoint`, `help` and the module's own `__loader__`, `__spec__` and `__builtins__`; a special name, attribute, imported name (of any module, project or outside, relative or not) or `match` class pattern keyword only from a safe list (the special methods, which are implicitly run, and plain data such as `__name__` or `__mro__`), never `__dict__`, `__globals__`, `__self__`, `__getstate__`, `__setattr__`, `__getattribute__` or the others of `UNSAFE_DUNDERS`; no attribute of a frame, a traceback, a generator, a coroutine, a code object or a cell (taken from the running Python); no text that spells one of those as a word; `getattr`, `attrgetter` and `methodcaller` only called, with constant names; `__match_args__` only a tuple or list of constant texts; every outside name it imports or reads, as the index resolves it, from a list of outside modules and names read for this, each step of an attribute chain resolved on the running Python to a name the listed module itself gives, never a module it imports (`os.sys`, `gzip.builtins`) or an unsafe builtin under another spelling, and naming a function, a class, a typing form that refuses a new attribute, or an immutable constant of an exact built in type whose instances hold no attribute (a number, a text, bytes, `None`, a range, a compiled pattern, a `datetime` value, `timezone`, or a tuple or frozenset of these; never an enum member, a flag or a subclass instance), never a mutable value the module holds (`warnings.filters`, `logging.root`), so a method call that changes outside state (`warnings.filters.insert(...)`) cannot be written (`OUTSIDE_MODULES` and `OUTSIDE_NAMES`, which leave out `sys.modules`, `sys.meta_path`, `sys.path_hooks`, `sys._getframe`, `codecs`, `timeit`, `cProfile`, `doctest`, `inspect`, `importlib`, `pickle`, `typing.get_type_hints`, every private name, every `main` and every module not listed); no outside module read as a value; and no store into outside state of anything but a constant (`sys.stdin = Stdin()`). Anything else anywhere in the project makes every answer in either direction that would be `no` read `unknown` with `reason` `dynamic_code`. The lists are closed: the special and frame names are fixed by the language, and an outside name nobody read is refused, so neither an alias nor a module the list does not hold dodges the rule. A text that spells a name (`getattr(w, 'rank')`, `operator.methodcaller('run')`) reads that name as a value, so every function of that last name is implicitly run.

A `no` answer, in either direction, carries `files`, each file the answer rests on (`file`, and the `sha256` it had when indexed). These are every indexed file, since a `no` rests on facts of the whole project (no other function has a name a call looks up, no file reads a function as a value, holds reflection or a node kind the walk has no rule for). It also carries `index_digest`, one sha256 over a `path<TAB>sha256` line per indexed file in path order, the digest the contract and certificate designs bind to. A caller compares the files with the disk and the digest with the index it holds. A `no` whose files changed since indexing says nothing about the code as it is now.

`reaches F --contract FILE` checks the contract's statements on the index first, as `contracts` does (below), and the walk uses only a statement that holds. A broken, unchecked or unknown statement is not used, so the answer is exactly the one without it, and no statement's failure makes an answer `no`. A held test_roots is used unless `F` or a protected name is in the test roots. It hides every row of every test file from the walk, so no test symbol is a start, an implicitly run function, a candidate of an unknown call, a holder, a function value, a reflection or a node of either closure. A `no` still rests on every indexed file, test files too, and its `index_digest` is the `binding` the contract was checked on. What protected code does then means what it does when no test runs. A held no_rebinding is used by nothing at widening rules version 8, since a call through a name may still be a call of outside code or of a lambda a variable holds.

When Context Cloud finds no path to the protected set, `engines` checks every call site whose caller is in the reach closure. Where another engine gives a definite different target inside the repository at one of those sites, or several targets (`candidates`) of which some inside the repository are not Context Cloud's, each such target is one more possible edge from the site's caller, at `unknown` (a class adds its constructor too). A target that is a method makes the answer `unknown`. An engine names the method of the receiver's declared class, and what runs may be an override below that class, in a class the index may not hold, or a function of any name bound to the method's name in a way that leaves no trace in the index (a computed `setattr`, an import or an assignment expression in a class body, a store through `locals()`, a call of `type` with a dict). No set of functions the index can name is sure to hold it. So only a function or a class target is walked. For `reaches --reverse --added`, an engine's target counts as a name the site may run, so a function the edit adds with that last name makes the answer `unknown`. The walk runs again on the widened graph with every rule above, and the call sites of the new closure are checked in turn, until a round adds no edge. The answer stays `no` only when the final closure still holds no protected function and no other rule makes it `unknown`. It then carries `"disagreements_absorbed": true`, and `engines` still lists the disagreeing calls. Otherwise `certainty` is `unknown` and `reason` is `engine_disagreement`. A disagreeing target that is not a function, method or class of the index (a module, a variable, a name the index spells otherwise) cannot be walked from, so it makes the answer `unknown` too. So a `no` is sound relative to the union of the targets inside the repository that the engines name at Context Cloud's own call sites. An engine target outside the repository is not one of them, nor is an edge an engine records at a call site Context Cloud does not have. `disagreement_edges` says what the widening added, when it added anything: `added`, the number of distinct edges, `by_engine`, how many of them each engine named, and `rounds`, how many times the walk ran again. An engine counts in `engines_agree` only when it answered at every call site of the final closure and named a target Context Cloud names there, so an engine whose disagreement was absorbed counts in `engines_disagree` and never as agreeing.

## contracts

`contextcloud contracts --contract FILE` checks each statement of a contract on the index (`--contract -` reads it from standard input). The contract is JSON, `{"format": 1, "statements": [{"statement": "test_roots", "globs": ["tests/**", "**/conftest.py"]}, {"statement": "no_rebinding"}]}`. A glob is a path relative to the repository, with `**/` for any directories, `**` for anything and `*` and `?` within one part.

| key | meaning |
| --- | --- |
| `format` | the statement format version this Context Cloud knows (1) |
| `binding` | the sha256 of one `path<TAB>sha256` line per indexed file, in path order. A reader that uses a statement checks on every call that the disk gives the same digest, since a statement is about the whole program |
| `statements` | one entry per statement, in the contract's order: `statement`, `state` (`holds`, `broken` or `unchecked`), `witness` (for `broken`: `file`, `line`, `col` and `what`), `reason` (for `unchecked`) and `uses` (what a walk may use: for test_roots `globs` and `test_files`) |
| `problem` | when the file is not a contract (not JSON, or no list of statements), why; `statements` is then empty |

A statement or a statement format version this Context Cloud does not know, arguments it cannot read, and a file the check reads that is not on the disk as the index holds it, or cannot be parsed, read `unchecked`.

test_roots says the indexed files matching its globs are tests and no other file reaches them. It is broken by a file outside the roots that imports a module inside them (absolute, relative, or a bare name a test module's last name spells), imports a test runner (`pytest`, `unittest` other than `unittest.mock`, `doctest`, `nose`), holds a text with no white space (a dotted name, a path or an entry point `module:attr`) that names a test module, a test symbol or a top package only tests have, or, in a package's `__init__.py`, a text naming a test module of that package (`__all__`), and by an entry point, script or plugin section of `pyproject.toml` or `setup.cfg` that names one. A call, store or value flow from outside the roots into a test symbol needs a value or module a test made, which exists only once a test module runs, so these are the routes. Docstrings and texts with white space are prose or command lines, which no import reads. A file under the roots may also be read as data, and an edit to it would then change what production code does, so test_roots holds only when no production file can read a file by any route: the reflection allowlist holds on every production file (as `dynamic_code`, which keeps out `importlib`, `pkgutil`, `linecache`, `runpy` and every package outside the standard library), and no production file names an outside name that reaches the file system by a path (`FILE_READERS` in contextcloud/contracts.py: the builtin `open`, `io`, `os`, `pathlib`, `glob`, `shutil`, `tempfile`, the archive and database modules, `subprocess`, sockets, `sys.path` and the logging file handlers, among others). Otherwise it reads `unchecked` with the place, since a read cannot be ruled out, and it is not used.

no_rebinding says every name outside the test roots (everywhere when test_roots does not hold) is bound once and looked up by name. It is broken by reflection or code run from a string (as `dynamic_code` above), `setattr`, `delattr`, `__setattr__` or `__delattr__`, a `global` statement, a name of a module or class body bound by a def, class or import and bound again, an import in a class body, an assignment expression, and an attribute store that is not into an instance: into a special attribute, into a name the file binds to an import, class or def or an attribute of one, through `cls` or a class method's first parameter, through `type(...)`, `super()` or `__class__`, or of a name the index does not record as stored.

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

## between

`contextcloud between A B` takes two modules, packages, dotted name prefixes, or repository file paths. A file path stands for its module. The command refuses two names that overlap and exits 2, as it does for a name that matches nothing.

| key | meaning |
| --- | --- |
| `a`, `b` | the two names as the index spells them |
| `cap` | the most edges listed per list, or `null` with `--all` |
| `a_to_b`, `b_to_a` | calls from `a` into `b`, and from `b` into `a` |
| `imports` | the same two lists for import statements: `imports.a_to_b` and `imports.b_to_a` |

Each list has `counts`, `shown`, `truncated`, and `edges`. `counts` has `total`, `certain`, `likely`, and `unknown` and is always the true count. `edges` is ordered certain first, then by file and line, and holds at most `cap` entries.

A call edge has `caller`, `callee`, `certainty`, `file`, `line`, and `col`. An import edge has `importer` (the module that holds the statement), `name` (the local name it binds), `imports` (what it imports), `certainty`, `file`, and `line`. Calls inside `a` or inside `b` are not counted. A call with no known target belongs to neither side and is not counted.

An error (nothing found, or an overlap) goes to stderr as plain text with exit status 2 and no JSON on stdout.

## outline

`contextcloud outline X` takes a module, a package, or a repository file path. A class or other dotted name prefix is accepted too.

| key | meaning |
| --- | --- |
| `name` | the name as the index spells it (the module, for a file) |
| `kind` | `file`, `module`, `package`, or `name` |
| `count`, `shown`, `truncated`, `cap` | the true number of symbols, how many are listed, and the cap (`null` with `--all`) |
| `symbols` | list of `{name, kind, file, line}`, ordered by file then line |
| `submodules` | for a package only: list of `{module, symbols}` |

Parameters and local variables are not listed.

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
