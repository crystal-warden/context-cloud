# SPDX-License-Identifier: Apache-2.0
"""The review of the disagreement widening, each of its fixtures as a test (cli._widen, edge_evidence._agreement).

An engine that is a type checker names the method of the receiver's declared class, and the method that runs may be an
override below it. An engine that names several targets names a set that may hold the one that runs. Each fixture is
ordinary code where the function that runs reaches the protected one, so each must read `unknown` (or `certain`),
never `no`. The engine answers are recorded at the call sites marked `# @name`. Two fixtures run the real Pyrefly when
it is found."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from contextcloud import cli
from contextcloud.engines.pyrefly import Answer, Target, find_binary
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PAY = "def charge(total):\n    print('CHARGE RAN')\n    return total\n"
SHAPES = ("from payments import charge\n\n\n"
          "class Base:\n    def run(self, t):\n        return t\n\n\n"
          "class Derived(Base):\n    def run(self, t):\n        return charge(t)  # @derived\n\n\n"
          "class Other(Base):\n    def run(self, t):\n        return t + 1\n\n\n"
          "def plain(t):\n    return t\n")
SAFE = ("from shapes import plain\n\n\n"
        "def helper(t):\n    return plain(t)  # @helper\n\n\n"
        "def entry(t):\n    return helper(t)  # @entry\n")
TOOLS = ("from payments import charge\n\n\ndef a(total):\n    return total\n\n\n"
         "def d(total):\n    return charge(total)  # @d\n")
SAFE2 = ("from tools import a\n\n\ndef helper(total):\n    return a(total)  # @helper\n\n\n"
         "def entry(total):\n    return helper(total)  # @entry\n")


def definite(target):
    return {"status": "definite", "targets": [Target(target, "x.py", 1, "function")]}


def candidates(*targets):
    return {"status": "candidates", "targets": [Target(t, "x.py", 1, "function") for t in targets]}


class Marked:
    """An engine whose answers are recorded by the marker comment on the call's line."""
    name = "pyrefly"
    version = "pyrefly 1.4.0 (recorded)"
    snapshot = 1
    reason = None
    available = True

    def __init__(self, root, marks):
        self.root, self.marks = Path(root), dict(marks)

    def resolve_calls(self, file, sites):
        out = []
        for line, col in sites:
            text = (self.root / file).read_text().splitlines()[line - 1]
            mark = text.split("# @", 1)[1].strip() if "# @" in text else None
            out.append(Answer(file, line, col, **(self.marks.get(mark) or {"status": "unavailable", "why": "none"})))
        return out

    def set_buffer(self, file, text):
        return True

    def drop_buffer(self, file):
        pass

    def saved(self, changed=(), deleted=(), created=()):
        return True

    def close(self):
        pass


def build(tmp_path, monkeypatch, files, marks=None, engine=None):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in files.items():
        (root / rel).write_text(text)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    Indexer(root, store, evidence=[engine if engine is not None else Marked(root, marks)]).index_all()
    store.db.commit()
    return root, index, store


def reaches(capsys, index, fn, protected, reverse=False, added=False):
    argv = ["reaches", fn, "--protected", protected, "--index", str(index), "--json"]
    argv += (["--reverse"] if reverse else []) + (["--added"] if added else [])
    code = cli.main(argv)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def blocks(out):
    return out["certainty"] in ("unknown", "certain", "likely")


AGREE = {"entry": definite("safe.helper"), "derived": definite("payments.charge")}


# ------------------------------------------------------------------------- an engine's method target and its overrides
def test_override_an_engines_base_method_target_takes_in_the_override_forward_and_reverse(tmp_path, monkeypatch, capsys):
    """The engine names shapes.Base.run at helper's call. shapes.Derived.run overrides it and calls the protected
    function. The method target stands for every `run`, so both directions read `unknown`."""
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": SHAPES, "safe.py": SAFE},
                            {**AGREE, "helper": definite("shapes.Base.run")})
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert fwd["certainty"] == "unknown" and fwd["reason"] == "engine_disagreement"
    rev = reaches(capsys, index, "shapes.Derived.run", "safe.entry", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev
    store.close()


def test_override_an_added_function_of_the_engines_method_target_name_reads_unknown(tmp_path, monkeypatch, capsys):
    """The `--added` form. The protected reach holds a call the engine resolves to shapes.Base.run, and an edit adds
    shapes.Sub.run. The site's own name is `plain`, but the engine's target is a name the site may run."""
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": SHAPES, "safe.py": SAFE},
                            {**AGREE, "helper": definite("shapes.Base.run")})
    out = reaches(capsys, index, "shapes.Sub.run", "safe.entry", reverse=True, added=True)
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


def test_added_a_function_targets_other_name_is_not_a_hit(tmp_path, monkeypatch, capsys):
    """The control for `hit`. The engine's target is a function, `safe.entry` (a cycle), which the widening walks.
    An added function of another last name stays `no`, its disagreement absorbed; one of that last name is a hit."""
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": SHAPES, "safe.py": SAFE},
                            {**AGREE, "helper": definite("safe.entry")})
    out = reaches(capsys, index, "shapes.Sub.walk", "safe.helper", reverse=True, added=True)
    assert out["certainty"] == "no" and out["disagreements_absorbed"] is True
    out = reaches(capsys, index, "shapes.Sub.entry", "safe.helper", reverse=True, added=True)
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


# ------------------------------------------------------------------------- an engine that names several targets
def test_candidates_an_engine_that_names_several_targets_walks_each_one(tmp_path, monkeypatch, capsys):
    """The engine answers `candidates` (tools.a or tools.d) at helper's call, and tools.d calls the protected function.
    Each in repository target Context Cloud does not name is one more possible edge."""
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "tools.py": TOOLS, "safe.py": SAFE2},
                            {"entry": definite("safe.helper"), "d": definite("payments.charge"),
                             "helper": candidates("tools.a", "tools.d")})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["engines"][0]["verdict"] == "disagree"
    assert [e["target"] for e in out["engines"][0]["edges"]] == ["tools.d"]
    store.close()


def test_candidates_that_lead_nowhere_near_protected_code_read_no(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "tools.py": TOOLS, "safe.py": SAFE2},
                            {"entry": definite("safe.helper"), "d": definite("payments.charge"),
                             "helper": candidates("tools.a", "safe.entry")})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["disagreements_absorbed"] is True
    assert out["disagreement_edges"]["added"] == 1
    store.close()


def test_candidates_that_are_all_context_clouds_own_add_nothing(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "tools.py": TOOLS, "safe.py": SAFE2},
                            {"entry": definite("safe.helper"), "d": definite("payments.charge"),
                             "helper": candidates("tools.a")})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and "disagreement_edges" not in out and out["engines_disagree"] == 0
    store.close()


# ------------------------------------------------------------------------- the real Pyrefly
PYREFLY = find_binary()
REAL_SHAPES = ("from payments import charge\n\n\n"
               "class Base:\n    def run(self, t):\n        return t\n\n\n"
               "class Derived(Base):\n    def run(self, t):\n        return charge(t)\n\n\n"
               "class Other(Base):\n    def run(self, t):\n        return t + 1\n\n\n"
               "class Holder:\n    worker: Base\n\n    def __init__(self):\n        self.worker = Other()\n\n"
               "    def use(self, w):\n        self.worker = w\n")
REAL = {
    "setter_method": {"safe.py": ("import shapes\n\n\ndef helper(t):\n    h = shapes.Holder()\n    h.use(shapes.Derived())\n"
                                  "    return h.worker.run(t)\n\n\ndef entry(t):\n    return helper(t)\n")},
    "store_other_module": {"safe.py": ("import shapes\n\nHOLDER = shapes.Holder()\n\n\ndef helper(t):\n"
                                       "    return HOLDER.worker.run(t)\n\n\ndef entry(t):\n    return helper(t)\n"),
                           "boot.py": "import safe\nimport shapes\n\nsafe.HOLDER.worker = shapes.Derived()\n"},
}


def _real(tmp_path, monkeypatch, files):
    monkeypatch.setenv("CONTEXTCLOUD_PYREFLY", str(PYREFLY))
    return build(tmp_path, monkeypatch, files, engine="pyrefly")


def _runs_charge(root, boot):
    pre = "import boot; " if boot else ""
    return "CHARGE RAN" in subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); {pre}import safe; safe.entry(1)"],
        capture_output=True, text=True).stdout


@pytest.mark.skipif(PYREFLY is None, reason="pyrefly is not installed (set CONTEXTCLOUD_PYREFLY)")
@pytest.mark.parametrize("name", sorted(REAL))
def test_override_real_pyrefly_names_the_declared_base_method_and_the_override_runs(tmp_path, monkeypatch, capsys,
                                                                                    name):
    """Context Cloud resolves `….worker.run(t)` for certain to shapes.Other.run, Pyrefly to shapes.Base.run (the
    declared type), and at run time shapes.Derived.run runs, which calls the protected function."""
    files = {"payments.py": PAY, "shapes.py": REAL_SHAPES, **REAL[name]}
    root, index, store = _real(tmp_path, monkeypatch, files)
    assert _runs_charge(root, "boot.py" in files)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(fwd) and "disagreements_absorbed" not in fwd
    rev = reaches(capsys, index, "shapes.Derived.run", "safe.helper", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev
    store.close()


@pytest.mark.skipif(PYREFLY is None, reason="pyrefly is not installed (set CONTEXTCLOUD_PYREFLY)")
def test_candidates_real_pyrefly_names_two_targets_one_of_which_runs_protected_code(tmp_path, monkeypatch, capsys):
    """The attribute is declared `Other | Derived`. Pyrefly answers `candidates` with both. Derived.run runs."""
    shapes = REAL_SHAPES.replace("worker: Base", "worker: \"Other | Derived\"")
    root, index, store = _real(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": shapes,
                                                       **REAL["setter_method"]})
    assert _runs_charge(root, False)
    status = store.db.execute("SELECT status FROM edge_evidence WHERE file = 'safe.py' AND line = 7").fetchone()
    assert status == ("candidates",)
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(out) and "disagreements_absorbed" not in out
    store.close()


# ------------------------------------------------------------------------- an override bound by assignment (recheck)
BOUND = {
    "class_variable": "def _loud(self, t):\n    return charge(t)\n\n\nclass Derived(Base):\n    run = _loud\n\n\n",
    "stored_on_the_class": ("def _loud(self, t):\n    return charge(t)\n\n\nclass Derived(Base):\n    pass\n\n\n"
                            "Derived.run = _loud\n\n\n"),
}
BOUND_HEAD = "from payments import charge\n\n\nclass Base:\n    def run(self, t):\n        return t\n\n\n"
BOUND_TAIL = ("class Other(Base):\n    def run(self, t):\n        return t + 1\n\n\n"
              "class Holder:\n    worker: Base\n\n    def __init__(self):\n        self.worker = Other()\n\n"
              "    def use(self, w):\n        self.worker = w\n\n\n"
              "def plain(t):\n    return t\n")


@pytest.mark.parametrize("name", sorted(BOUND))
def test_held_name_an_override_bound_by_assignment_reads_unknown_both_ways(tmp_path, monkeypatch, capsys, name):
    """The recheck's finding. Derived binds `run` to `_loud` by assignment, so the function that runs is not named
    `run`. `run` is a name a value is held under, so the engine's method target reads `unknown`."""
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": BOUND_HEAD + BOUND[name] + BOUND_TAIL,
                                                    "safe.py": SAFE},
                            {"entry": definite("safe.helper"), "helper": definite("shapes.Base.run")})
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(fwd) and "disagreements_absorbed" not in fwd       # `_loud` is read as a value, so implicitly run
    rev = reaches(capsys, index, "shapes._loud", "safe.helper", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev
    store.close()


def test_held_name_the_reverse_walks_own_rule_reads_the_same_name_as_unnamed(tmp_path, monkeypatch, capsys):
    """The rule the widening copies: with no second engine, an unknown call `w.run(t)` in the protected reach, where
    `run` is also a class variable, is `unnamed` and the reverse answer is `unknown`."""
    safe = "import shapes\n\n\ndef helper(w, t):\n    return w.run(t)\n"
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": BOUND_HEAD + BOUND["class_variable"]
                                                    + BOUND_TAIL, "safe.py": safe}, {})
    assert reaches(capsys, index, "shapes._loud", "safe.helper", reverse=True)["certainty"] == "unknown"
    store.close()


@pytest.mark.skipif(PYREFLY is None, reason="pyrefly is not installed (set CONTEXTCLOUD_PYREFLY)")
@pytest.mark.parametrize("name", sorted(BOUND))
def test_held_name_real_pyrefly_an_override_bound_by_assignment(tmp_path, monkeypatch, capsys, name):
    files = {"payments.py": PAY, "shapes.py": BOUND_HEAD + BOUND[name] + BOUND_TAIL, **REAL["setter_method"]}
    root, index, store = _real(tmp_path, monkeypatch, files)
    assert _runs_charge(root, False)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(fwd) and "disagreements_absorbed" not in fwd
    rev = reaches(capsys, index, "shapes._loud", "safe.helper", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev
    store.close()


def test_path_an_engine_that_names_two_targets_on_a_certain_path_disagrees(tmp_path, monkeypatch, capsys):
    """The several targets rule holds on a found path too: Context Cloud's target and one more inside the repository
    read `disagree`, which PrismPath reads `unknown`, the restrictive value."""
    tools = TOOLS.replace("def d(", "def c(total):\n    return total\n\n\ndef d(")
    _, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "tools.py": tools, "safe.py": SAFE2},
                            {"entry": definite("safe.helper"), "helper": candidates("tools.a", "tools.c")})
    out = reaches(capsys, index, "safe.entry", "tools.a")
    assert out["certainty"] == "certain" and out["engines_disagree"] == 1
    store.close()



# ------------------------------------------------------------------------- every way to bind a method name (second recheck)
# How `Derived` gets its `run`, and the function that then runs. The first group leaves no store or class variable
# named `run` in the index. Every form reads `unknown` (or finds the path) both ways: a method target is never walked,
# and the reverse walk reads any unknown call it cannot tie to outside code as `unknown`.
FORM_HEAD = ("from payments import charge\n\n\n"
             "class Base:\n    def run(self, t):\n        return t\n\n\n"
             "def _loud(self, t):\n    return charge(t)\n\n\n")
FORM_TAIL = ("class Other(Base):\n    def run(self, t):\n        return t + 1\n\n\n"
             "class Holder:\n    worker: Base\n\n    def __init__(self):\n        self.worker = Other()\n\n"
             "    def use(self, w):\n        self.worker = w\n\n\n"
             "def plain(t):\n    return t\n")
LOUD = "from payments import charge\n\n\ndef shout(self, t):\n    return charge(t)\n"
FORMS = {
    # no store or class variable named `run`
    "setattr_computed_name": ("class Derived(Base):\n    pass\n\n\nfor _k, _v in {'run': _loud}.items():\n"
                              "    setattr(Derived, _k, _v)\n\n\n", "shapes._loud"),
    "import_as_in_class_body": ("class Derived(Base):\n    from loud import shout as run\n\n\n", "loud.shout"),
    "walrus_in_class_body": ("class Derived(Base):\n    x = (run := _loud)\n\n\n", "shapes._loud"),
    "locals_in_class_body": ("class Derived(Base):\n    locals()['run'] = _loud\n\n\n", "shapes._loud"),
    "type_call_with_a_dict": ("Derived = type('Derived', (Base,), {'run': _loud})\n\n\n", "shapes._loud"),
    "class_dict_through_vars": ("class Derived(Base):\n    pass\n\n\n_name = 'r' + 'un'\n"
                                "type.__setattr__(Derived, _name, _loud)\n\n\n", "shapes._loud"),
    "exec_in_class_body": ("class Derived(Base):\n    exec('run = _loud')\n\n\n", "shapes._loud"),
    # a store, a class variable or a def of the name, or a construct Context Cloud reads
    "def_override": ("class Derived(Base):\n    def run(self, t):\n        return _loud(self, t)\n\n\n", "shapes._loud"),
    "class_variable": ("class Derived(Base):\n    run = _loud\n\n\n", "shapes._loud"),
    "stored_on_the_class": ("class Derived(Base):\n    pass\n\n\nDerived.run = _loud\n\n\n", "shapes._loud"),
    "setattr_constant": ("class Derived(Base):\n    pass\n\n\nsetattr(Derived, 'run', _loud)\n\n\n", "shapes._loud"),
    "class_decorator_store": ("def add(cls):\n    cls.run = _loud\n    return cls\n\n\n@add\nclass Derived(Base):\n"
                              "    pass\n\n\n", "shapes._loud"),
    "class_decorator_setattr": ("def add(cls):\n    setattr(cls, 'run', _loud)\n    return cls\n\n\n@add\n"
                                "class Derived(Base):\n    pass\n\n\n", "shapes._loud"),
    "metaclass_new": ("class Meta(type):\n    def __new__(m, name, bases, ns):\n        ns['run'] = _loud\n"
                      "        return super().__new__(m, name, bases, ns)\n\n\nclass Derived(Base, metaclass=Meta):\n"
                      "    pass\n\n\n", "shapes._loud"),
    "init_subclass": ("class Base2(Base):\n    def __init_subclass__(cls):\n        setattr(cls, 'run', _loud)\n\n\n"
                      "class Derived(Base2):\n    pass\n\n\n", "shapes._loud"),
    "property": ("class Derived(Base):\n    @property\n    def run(self):\n        return lambda t: _loud(self, t)\n\n\n",
                 "shapes._loud"),
    "descriptor": ("class Runner:\n    def __get__(self, obj, cls):\n        return lambda t: _loud(obj, t)\n\n\n"
                   "class Derived(Base):\n    run = Runner()\n\n\n", "shapes._loud"),
    "mixin": ("class Mix:\n    def run(self, t):\n        return _loud(self, t)\n\n\nclass Derived(Mix, Base):\n"
              "    pass\n\n\n", "shapes._loud"),
    "for_in_class_body": ("class Derived(Base):\n    for run in (_loud,):\n        pass\n\n\n", "shapes._loud"),
    "alias_of_a_method": ("class Derived(Base):\n    def _inner(self, t):\n        return _loud(self, t)\n"
                          "    run = _inner\n\n\n", "shapes._loud"),
    "partialmethod": ("import functools\n\n\nclass Derived(Base):\n    run = functools.partialmethod(_loud)\n\n\n",
                      "shapes._loud"),
    "store_on_the_base": ("class Derived(Base):\n    pass\n\n\nBase.run = _loud\n\n\n", "shapes._loud"),
    "setattr_on_the_instance": ("class Derived(Base):\n    def __init__(self):\n"
                                "        setattr(self, 'run', lambda t: _loud(self, t))\n\n\n", "shapes._loud"),
    "instance_dict": ("class Derived(Base):\n    def __init__(self):\n"
                      "        self.__dict__['run'] = lambda t: _loud(self, t)\n\n\n", "shapes._loud"),
}
FORM_SAFE = ("import shapes\n\n\ndef helper(t):\n    h = shapes.Holder()\n    h.use(shapes.Derived())\n"
             "    return h.worker.run(t)  # @helper\n\n\ndef entry(t):\n    amount = 2\n    return helper(amount)\n")
FORM_SAFE_NO_ENGINE = ("import shapes\n\n\ndef helper(w, t):\n    return w.run(t)\n\n\n"
                       "def entry(t):\n    return helper(shapes.Derived(), t)\n")


def _form_files(name, safe):
    return {"payments.py": PAY, "loud.py": LOUD, "shapes.py": FORM_HEAD + FORMS[name][0] + FORM_TAIL, "safe.py": safe}


def _form_runs_charge(root):
    return "CHARGE RAN" in subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); import safe; safe.entry(1)"],
        capture_output=True, text=True).stdout


@pytest.mark.parametrize("name", sorted(FORMS))
def test_binding_form_an_engines_method_target_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """Recorded engine: it names shapes.Base.run at the call, as a type checker does. Whatever way Derived binds
    `run`, the answer is never `no`, both ways."""
    root, index, store = build(tmp_path, monkeypatch, _form_files(name, FORM_SAFE),
                               {"helper": definite("shapes.Base.run")})
    assert _form_runs_charge(root)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(fwd) and "disagreements_absorbed" not in fwd, fwd
    rev = reaches(capsys, index, FORMS[name][1], "safe.helper", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev, rev
    store.close()


@pytest.mark.parametrize("name", sorted(FORMS))
def test_binding_form_with_no_engine_the_reverse_walk_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """No second engine. The protected helper calls `w.run(t)` on a parameter, an unknown call. Whatever way Derived
    binds `run`, the reverse answer for the function that runs is never `no`."""
    root, index, store = build(tmp_path, monkeypatch, _form_files(name, FORM_SAFE_NO_ENGINE), {})
    assert _form_runs_charge(root)
    rev = reaches(capsys, index, FORMS[name][1], "safe.helper", reverse=True)
    assert blocks(rev), rev
    store.close()


def test_binding_form_a_bare_name_bound_through_globals_reads_unknown_with_no_engine(tmp_path, monkeypatch, capsys):
    """The same gap for a bare name: `hook` is bound only through `globals()`, so the call `hook(t)` names nothing the
    index holds, and the reverse walk reads it `unknown`."""
    shapes = "from payments import charge\n\n\ndef _loud(t):\n    return charge(t)\n\n\nglobals()['ho' + 'ok'] = _loud\n\n\n" \
             "def helper(t):\n    return hook(t)\n"
    safe = "import shapes\n\n\ndef entry(t):\n    return shapes.helper(t)\n"
    root, index, store = build(tmp_path, monkeypatch, {"payments.py": PAY, "shapes.py": shapes, "safe.py": safe}, {})
    assert _form_runs_charge(root)
    rev = reaches(capsys, index, "shapes._loud", "shapes.helper", reverse=True)
    assert blocks(rev), rev
    store.close()


UNSEEN_REAL = ("setattr_computed_name", "import_as_in_class_body", "walrus_in_class_body", "locals_in_class_body",
               "type_call_with_a_dict")


@pytest.mark.skipif(PYREFLY is None, reason="pyrefly is not installed (set CONTEXTCLOUD_PYREFLY)")
@pytest.mark.parametrize("name", UNSEEN_REAL)
def test_binding_form_real_pyrefly_a_name_bound_with_no_store_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """The second recheck's fixtures, real Pyrefly, nothing recorded. Pyrefly names shapes.Base.run."""
    files = _form_files(name, FORM_SAFE.replace("  # @helper", ""))
    root, index, store = _real(tmp_path, monkeypatch, files)
    assert _form_runs_charge(root)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert blocks(fwd) and "disagreements_absorbed" not in fwd, fwd
    rev = reaches(capsys, index, FORMS[name][1], "safe.helper", reverse=True)
    assert blocks(rev) and "disagreements_absorbed" not in rev, rev
    store.close()
