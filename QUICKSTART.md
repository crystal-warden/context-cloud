# Quickstart

This walkthrough uses PyJWT. You will index the repository, name the functions that verify a signature, ask what reaches them, read the evidence for a single call, inspect unknown calls, and connect Claude Code over MCP.

Output below is trimmed for readability. `$DEMO` stands for your working folder and `$CHECKOUT` stands for your Context Cloud checkout.

You need Python 3.11 or newer, `uv` or `pip`, and a Context Cloud checkout.

## 1. Install

```sh
export CHECKOUT=/path/to/context-cloud
export DEMO=~/contextcloud-demo
mkdir -p "$DEMO"
uv venv -p 3.12 "$DEMO/venv"
VIRTUAL_ENV="$DEMO/venv" uv pip install -e "$CHECKOUT[mcp]"
export PATH="$DEMO/venv/bin:$PATH"
contextcloud --help
```

The help output lists eleven commands (`index`, `status`, `calls`, `reaches`, `why`, `unknowns`, `between`, `outline`, `audit`, `formats`, and `serve-mcp`).

This virtual environment is separate from your checkout environment. When you open a new terminal, set `DEMO` and add `$DEMO/venv/bin` to `PATH`.

## 2. Clone PyJWT and create a clean Python environment

```sh
cd "$DEMO"
git clone https://github.com/jpadilla/pyjwt pyjwt
git -C pyjwt checkout 16231ab
python3 -m venv --without-pip bare
```

The `bare` folder is an empty Python environment. Context Cloud reads your code against the packages installed in the Python environment you give it. By default it uses the environment it runs in. That environment already has PyJWT installed as a dependency of the MCP library, so calls into `jwt` would look shadowed by the installed package and come back unknown. Step 3 passes `--python bare/bin/python` so the repository's own `jwt` package is not shadowed. If you omit that flag, `index` prints a note reporting how many calls were shadowed.

## 3. Index

```sh
contextcloud index pyjwt --python bare/bin/python
contextcloud status
```

```text
indexed $DEMO/pyjwt
  26 files: 26 new or changed since the last index, 0 removed
  stored in $DEMO/.contextcloud/index.sqlite (19.4 MB)
  took 8.1 s
  calls: 2,891  certain 2,254  likely 167  unknown 470
```

```text
index        $DEMO/.contextcloud/index.sqlite (19.4 MB)
repository   $DEMO/pyjwt
indexed      revision 1, 2026-11-19 23:51:47 UTC (full index)
contents     26 files, 547 functions and methods, 56 classes
calls        2,891: certain 2,254, likely 167, unknown 470
value flow   58 calls through a value
python       bare/bin/python
```

The index is stored in one SQLite file under `.contextcloud/` in your current directory. Run `index` again after editing code and it reads only what changed. Later commands look for that default path, so run them from `$DEMO` or pass `--index PATH`.

Every call receives one of three verdicts. **Certain** means no certification rule finds a way for the call to run anything else. **Likely** means the target is inferred rather than confirmed. **Unknown** means the index will not claim a single target. See [README.md](README.md) for the assumptions behind a certain call.

## 4. Protect the signature verification functions

You choose which functions are protected. Here the protected set is the signature check helper and each algorithm's `verify` method.

```sh
cat > protected.txt <<'E'
# the functions that check a signature
jwt.api_jws.PyJWS._verify_signature
jwt.algorithms.NoneAlgorithm.verify
jwt.algorithms.HMACAlgorithm.verify
jwt.algorithms.RSAAlgorithm.verify
jwt.algorithms.RSAPSSAlgorithm.verify
jwt.algorithms.ECAlgorithm.verify
jwt.algorithms.OKPAlgorithm.verify
E
```

Every name must match a function, method, class, or module in the index. The command refuses an unknown name so a typo cannot silently report that nothing reaches it. If you only know the trailing part of a name, `contextcloud calls PyJWS._verify_signature` resolves it and lists its callers and callees.

```text
calls  api_jws  PyJWS._verify_signature

callees (11):
              _warnings.warn               certain  api_jws.py:443  [outside the project]
              builtins.dict.get            certain  api_jws.py:440  [outside the project]
              builtins.isinstance          certain  api_jws.py:408, 418  [outside the project]
  api_jws     PyJWS.get_algorithm_by_name  certain  api_jws.py:433
  exceptions  InvalidAlgorithmError        certain  api_jws.py:413, 416, 425 and 1 more
  exceptions  InvalidKeyError              certain  api_jws.py:441
  exceptions  InvalidSignatureError        certain  api_jws.py:446
  algorithms  Algorithm.check_key_length   unknown  api_jws.py:438
                why  overridable
  algorithms  Algorithm.prepare_key        unknown  api_jws.py:436
                why  overridable
  algorithms  Algorithm.verify             unknown  api_jws.py:445
                why  overridable
              alg_obj.prepare_key          unknown  api_jws.py:430  (no known target)
                why  unresolved

callers (1):
  api_jws  PyJWS.decode_complete  certain  api_jws.py:278
```

Names drop the shared `jwt.` package prefix by default. The module appears in its own column and file paths drop the shared `jwt/` folder prefix.

## 5. Ask what reaches them

```sh
contextcloud reaches PyJWT.decode --protected protected.txt
```

```text
reaches  certain   PyJWT.decode → PyJWS._verify_signature

  api_jwt  PyJWT.decode             certain  api_jwt.py:370
  ↓        PyJWT.decode_complete    certain  api_jwt.py:267
  ↓        PyJWS.decode_complete    certain  api_jws.py:278
  api_jws  PyJWS._verify_signature  protected
```

The answer is `certain`, `likely`, `unknown`, or `no`. A path is never stronger than its weakest call. Ask about a function that does not reach the protected set.

```sh
contextcloud reaches PyJWT.encode --protected protected.txt
```

```text
reaches  no   PyJWT.encode → none of the 7 protected names

  no call path from it to the protected set, and no call it could not resolve names a protected
  function.
  Caution: 4 calls inside the 31 functions it can reach are unknown, so this `no` holds only as far
  as the index can follow calls (see `contextcloud unknowns`).
```

Pay attention to the caution line. A `no` covers only calls the index could follow. Unresolved calls can still reach a protected function. Now ask about one algorithm's `verify` method alone.

```sh
contextcloud reaches PyJWT.decode --protected jwt.algorithms.HMACAlgorithm.verify
```

```text
reaches  unknown   PyJWT.decode → HMACAlgorithm.verify

  api_jwt     PyJWT.decode             certain  api_jwt.py:370
  ↓           PyJWT.decode_complete    certain  api_jwt.py:267
  ↓           PyJWS.decode_complete    certain  api_jws.py:278
  ↓           PyJWS._verify_signature  unknown  api_jws.py:445  ← weakest
  algorithms  HMACAlgorithm.verify     protected

  unknown because  overridable
    alg_obj is declared as Algorithm; 6 subclasses override verify, so any of them may run.
    (--long for the full witness)
```

## 6. Read a witness

A witness explains why a single call got its verdict. Ask about the last edge of the certain path at `jwt/api_jws.py:278`.

```sh
contextcloud why jwt/api_jws.py:278
```

```text
why  certain   api_jws.py:278
  PyJWS.decode_complete calls self._verify_signature → PyJWS._verify_signature

  rests on  rebound, patched, returned, overridable, descriptor, loaded, protocol, interface,
            declared   (--long for each one's evidence and what breaks it)
```

Each name lists an assumption that certification verified. If a later edit breaks any of those assumptions, the verdict changes. Pass `--long` to print each assumption's evidence and what edit would break it. Now inspect the unknown call at `jwt/api_jws.py:445`.

```sh
contextcloud why jwt/api_jws.py:445
```

```text
why  unknown   api_jws.py:445
  PyJWS._verify_signature calls alg_obj.verify

  unknown because  overridable
    alg_obj is declared as Algorithm; 6 subclasses override verify, so any of them may run.
    (--long for the full witness)
```

`why` exits with 0 for a certain call, 3 for a likely or unknown call, and 1 when no call exists at that location.

## 7. Inspect the unknowns

```sh
contextcloud unknowns --top 5
```

```text
470 of 2,891 calls are unknown (16.3%)

   417  unresolved
        The resolver found no definition for the name, usually because it lives in code outside the
        environment it was given or the object's type is not known.
        e.g. algorithms.py:200  algorithms.Algorithm.compute_hash_digest calls hashes.Hash
   ...
    19  outside_code
        The value comes from, or was handed to, code outside the project, which may call or replace
        it.
    16  overridable
        The object's class is only declared, and subclasses override the method, so any override may
        run.
    11  descriptor
        The call goes through a descriptor (a property or classmethod), whose own code is not
        followed.
     4  rebound
        The name is defined more than once in the project, so the call may run any of the
        definitions.

3 more in 3 other reasons (--top 8 shows them)
```

The command prints one plain sentence for each reason along with up to three example sites. Most of the `unresolved` calls here point into `cryptography`, which is absent from the `bare` environment. Indexing against a virtual environment that installs `cryptography` (without installing `pyjwt` itself) resolves those calls.

## Reading the output

Default output stays compact. Pass `--long` on any query command for full dotted names, call columns, and complete witnesses. Pass `--json` for one JSON object with the same facts, documented in [docs/cli-json.md](docs/cli-json.md). Colour and clickable file links appear only on a terminal. Set `NO_COLOR=1` or pass `--no-color` to turn them off.

## 8. Connect Claude Code over MCP

The index can be exposed to Claude Code as MCP tools (`reaches`, `on_path`, `context`, `witness`, `counter_witness`, `where`, `search`, `contested`, `model_audit`, `save`, and `buffer`). Register the server for your project with absolute paths so it starts from any directory.

```sh
claude mcp add contextcloud -- "$DEMO/venv/bin/contextcloud" serve-mcp --index "$DEMO/.contextcloud/index.sqlite"
```

You can also place a `.mcp.json` file in your project root and replace `$DEMO` with your absolute folder path.

```json
{
  "mcpServers": {
    "contextcloud": {
      "command": "/path/to/contextcloud-demo/venv/bin/contextcloud",
      "args": ["serve-mcp", "--index", "/path/to/contextcloud-demo/.contextcloud/index.sqlite"]
    }
  }
}
```

`serve-mcp` reads the repository path from the index metadata recorded by `index`. It writes only MCP protocol messages to stdout. In Claude Code, `/mcp` lists `contextcloud` once connected.

## Your own code

```sh
contextcloud index /path/to/your/repo --python /path/to/its/venv/bin/python
```

Point `--python` at the repository's own virtual environment, provided that environment does not contain an installed copy of the package you are indexing. Large repositories take longer on the initial full index, while later runs reindex only changed files and their dependents.
