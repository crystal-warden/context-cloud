"""The module a dotted name lies inside, by its prefixes.

`store.home_module` replaced a scan of every module of the repository (`max(m for m in modules if
name.startswith(m + "."))`, and in the indexer the same with `name == m` too) by a lookup of the name's dotted prefixes
in the set of modules. It must give the module the scan gave for every name, including the odd ones (an empty part, a
leading or trailing dot, a module named like a prefix of another's name).
"""
import itertools
import random

from contextcloud.store import home_module


def _scan(modules, name, itself=False):
    found = [m for m in modules if name.startswith(m + ".") or (itself and name == m)]
    return max(found, key=len, default=None)


def test_the_prefix_lookup_gives_the_scans_module():
    parts = ["a", "b", "ab", "", "pkg", "mod", "a.b"]
    names = {".".join(p) for n in range(1, 5) for p in itertools.product(parts, repeat=n)}
    rng = random.Random(7)
    for _ in range(40):
        modules = set(rng.sample(sorted(names), 25)) | {"", "a", "pkg.mod"}
        for name in names:
            for itself in (False, True):
                assert home_module(modules, name, itself) == _scan(modules, name, itself), (name, itself)
