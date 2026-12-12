# SPDX-License-Identifier: Apache-2.0
"""The pure list held by probes (rules version 7).

Outside code is pure when it runs, of what it is handed, only special methods, protocol names and the functions it is
handed. Every name `implicit.pure` accepts is checked here on the running Python: every pure builtin, every method of a
builtin type of `BUILTIN_SAMPLES` on a sample value, and every public function and class of every module of
`PURE_MODULES` (with every public method of each class, called on what the class built and with a probe as its own
object). Each is called with probe objects in every position, by every keyword its signature names, and with no
argument, with `sys.stdin`, `sys.stdout` and `sys.stderr` replaced by probes, and what it returns is combined with
probes and dicts by the common operators. A probe answers every attribute with another probe, and records a call of
any name that is not a special method or a protocol name. An entry that records one, or does not return, is not pure
and must be in `NOT_PURE`. Each entry runs in a forked process with a deadline."""
import importlib
import inspect
import json
import os
import select
import signal
import sys
import tempfile
import time

import pytest

from contextcloud import implicit


def _dunder(name):
    return name.startswith("__") and name.endswith("__")


class Probe:
    def __init__(self, log, name=None):
        object.__setattr__(self, "_log", log)
        object.__setattr__(self, "_name", name)

    def __getattr__(self, name):
        if name in ("_log", "_name"):
            raise AttributeError(name)
        return Probe(self._log, name)

    def __call__(self, *a, **k):
        name = self._name
        if name is not None and not _dunder(name) and name not in implicit.PROTOCOL_NAMES:
            self._log.append(name)
        return Probe(self._log)


class _Late(Exception):
    pass


def _late(*_):
    raise _Late()


def _attempt(fn, log, made=None, skip=()):
    p = lambda: Probe(log)  # noqa: E731
    shapes = [lambda: fn(), lambda: fn(p()), lambda: fn(p(), p()), lambda: fn(p(), p(), p()), lambda: fn("a", p()),
              lambda: fn("a", "b", p()), lambda: fn(1, p()), lambda: fn([1], p()), lambda: fn(b"a", p())]
    try:
        names = [q.name for q in inspect.signature(fn).parameters.values()
                 if q.kind in (q.POSITIONAL_OR_KEYWORD, q.KEYWORD_ONLY) and q.name not in skip]
        for name in names:
            shapes.append(lambda name=name: fn(**{name: p()}))
            shapes.append(lambda name=name: fn("a", **{name: p()}))
    except (TypeError, ValueError):
        pass
    for call in shapes:
        signal.setitimer(signal.ITIMER_REAL, 0.5)
        try:
            out = call()
            if made is not None:
                made.append(out)
            for op in (lambda: out | p(), lambda: out + p(), lambda: out == p(), lambda: out | {}, lambda: {} | out,
                       lambda: out + [], lambda: out < p(), lambda: str(out), lambda: hash(out),
                       lambda: next(iter(out))):
                try:
                    signal.setitimer(signal.ITIMER_REAL, 0.5)
                    op()
                except BaseException:  # noqa: BLE001
                    pass
        except BaseException:  # noqa: BLE001
            pass
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)


def _check(fn, skip=()):
    log = []
    sys.stdin, sys.stdout, sys.stderr = Probe(log), Probe(log), Probe(log)
    made = []
    _attempt(fn, log, made, skip)
    if isinstance(fn, type):
        for name in sorted(dir(fn)):
            if name.startswith("_"):
                continue
            try:
                member = getattr(fn, name)
            except Exception:  # noqa: BLE001
                continue
            if callable(member):
                _attempt(member, log, skip=skip)                 # unbound, with a probe as its own object
                for obj in made[:6]:
                    if isinstance(obj, fn):
                        try:
                            _attempt(getattr(obj, name), log, skip=skip)
                        except Exception:  # noqa: BLE001
                            pass
    return sorted(set(log))


def _isolated(fn, skip=(), seconds=30):
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                     # the child: probes, never returns into pytest
        os.close(r)
        try:
            os.chdir(tempfile.mkdtemp())
            signal.signal(signal.SIGALRM, _late)
            os.write(w, json.dumps(_check(fn, skip)).encode())
        except BaseException as exc:  # noqa: BLE001
            os.write(w, json.dumps(["ERROR " + type(exc).__name__]).encode())
        os._exit(0)
    os.close(w)
    deadline, data = time.time() + seconds, b""
    while time.time() < deadline:
        ready, _, _ = select.select([r], [], [], 0.2)
        if ready:
            chunk = os.read(r, 65536)
            if not chunk:
                break
            data += chunk
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    os.waitpid(pid, 0)
    os.close(r)
    return json.loads(data) if data else ["did not return"]


SAMPLES = {"str": "a", "bytes": b"a", "bytearray": bytearray(b"a"), "list": [1], "dict": {1: 1}, "set": {1},
           "frozenset": frozenset({1}), "tuple": (1,), "int": 1, "float": 1.0, "complex": 1j, "bool": True,
           "object": object(), "range": range(2), "slice": slice(1), "memoryview": memoryview(b"a")}


def _entries():
    out = [f"builtins.{n}" for n in sorted(implicit.PURE_BUILTINS)]
    for t in implicit.BUILTIN_SAMPLES:
        out += [f"builtins.{t}.{m}" for m in sorted(dir(SAMPLES[t])) if m not in implicit.LOOKUP_METHODS]
    for entry in implicit.PURE_MODULES:
        if "." in entry and entry not in implicit._MODULE_ENTRIES:
            out.append(entry)
            continue
        for name in sorted(implicit.public_callables(entry)):
            out.append(f"{entry}.{name}")
    return [e for e in out if implicit.pure(e)]


def _resolve(full):
    if full.startswith("builtins.") and full.count(".") == 2:
        _, t, m = full.split(".")
        return getattr(SAMPLES[t], m)
    parts = full.split(".")
    for i in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        for part in parts[i:]:
            obj = getattr(obj, part)
        return obj
    raise ImportError(full)


def test_the_sample_table_and_the_pure_builtin_types_agree():
    assert set(SAMPLES) == set(implicit.BUILTIN_SAMPLES)


@pytest.mark.parametrize("entry", _entries())
def test_every_pure_entry_calls_no_plain_method_of_a_probe(entry):
    skip = (implicit.CLASS_PARAMETERS[entry],) if entry in implicit.CLASS_PARAMETERS else ()
    assert _isolated(_resolve(entry), skip) == [], entry


@pytest.mark.parametrize("entry", ["json.load", "dataclasses.fields", "collections.ChainMap", "string.capwords",
                                   "base64.encode", "shlex.split"])
def test_the_probes_find_an_entry_that_calls_back(entry):
    """The probes are able to see a call back: these entries call one and are off the list."""
    assert _isolated(_resolve(entry)) != []
    assert not implicit.pure(entry)


def test_a_function_a_module_gains_is_pure_only_once_the_probes_hold_it(monkeypatch):
    """A prefix brings in only the public functions and classes of the module on the running Python, each of which
    this file probes, and never a submodule or a private name."""
    assert not implicit.pure("collections.abc.MutableSequence.extend")
    assert not implicit.pure("json._default_encoder.encode")
    assert not implicit.pure("json.tool.main")
    assert implicit.pure("collections.deque.append")


def test_command_line_entries_of_pure_modules_are_not_pure():
    """`base64.main`, `uuid.main` and `random._test` read `sys.argv` and `sys.stdin` (or write `sys.stdout`), whose
    plain methods a project can replace. Under pytest's own input capture the probe of `base64.main` passes for the
    wrong reason (it fails before it reads), so these entries are held off the list by name."""
    from contextcloud import implicit
    for name in ("base64.main", "uuid.main", "random._test"):
        assert name in implicit.NOT_PURE, name
