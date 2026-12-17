"""The workspace's edge: the installed distributions and the standard library that its code resolves into.

The index reads only the workspace (closed-world analysis). Jedi still reads installed code to resolve a site, so
an edge can land in a package: `requests.get(url)` is `requests.api.get`. That binding is certain; nothing past it was
examined, and no certification rule ran over the package. Each such edge therefore carries where it landed (`outside`:
`package`, `stdlib` or `outside` for code on the path that no distribution owns), the distribution, its version and a
hash of its sources, and says so in plain words (`boundary_note`).

This module reads the environment the way `importlib.metadata` does, from the `.dist-info` folders of the search path, and
never imports Jedi, so a check that nothing changed costs a directory listing and a few hashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from importlib.metadata import PathDistribution
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

STDLIB = "python"
LABEL = "binding certain; interior unexamined"
SOURCE_SUFFIXES = (".py", ".pyi")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def boundary_note(kind: Optional[str], dist: Optional[str], version: Optional[str]) -> Optional[str]:
    """The words shown beside an edge that leaves the workspace."""
    if kind == "package":
        return f"in {dist} {version}; Context Cloud does not read inside installed packages"
    if kind == "stdlib":
        return f"in Python {version}'s standard library; Context Cloud does not read inside it"
    if kind == "outside":
        return f"in {dist}, outside your workspace and not from an installed package; Context Cloud does not read inside it"
    return None


def boundary(kind: Optional[str], dist: Optional[str], version: Optional[str]) -> Optional[Dict]:
    """The machine-readable form of the same: what kind of place, which distribution, which version."""
    if not kind:
        return None
    out = {"kind": kind, "distribution": dist}
    if version:
        out["version"] = version
    out["label"] = LABEL
    return out


def short_label(kind: Optional[str], dist: Optional[str], version: Optional[str]) -> str:
    """`certain up to requests 2.34.2`: the label a terminal shows for a semantic edge that leaves the workspace."""
    if kind == "package":
        return f"certain up to {dist} {version}"
    if kind == "stdlib":
        return f"certain up to Python {version}'s standard library"
    return f"certain up to {dist}"


@dataclass
class Dist:
    name: str                       # as METADATA spells it
    version: str
    location: str                   # the folder holding the package and its .dist-info, resolved
    tops: List[str]                 # top-level modules and packages it installs (a stubs package: `x-stubs`)
    files: List[str]                # its .py and .pyi files, relative to the location
    typed: bool                     # ships py.typed
    entry_points: List[Tuple[str, str, str]] = field(default_factory=list)   # (group, name, "module:attr")
    _hash: Optional[str] = None

    @property
    def key(self) -> str:
        return canonical(self.name)

    def source_hash(self) -> str:
        """sha256 over the paths and bytes of the package's sources (the dependency study: 0.4 ms for requests), 16 hex digits."""
        if self._hash is None:
            digest = hashlib.sha256()
            for rel in sorted(self.files):
                digest.update(rel.encode() + b"\0")
                try:
                    digest.update(Path(self.location, rel).read_bytes())
                except OSError:
                    digest.update(b"\1missing")
                digest.update(b"\2")
            self._hash = digest.hexdigest()[:16]
        return self._hash

    def stub_for(self) -> Optional[str]:
        """The module a stubs-only distribution describes (`requests-stubs`, `types-requests`), else None."""
        for top in self.tops:
            if top.endswith("-stubs"):
                return top[:-len("-stubs")]
        return None


_READ: Dict[str, Tuple[tuple, Optional[Dist]]] = {}


def _stamp(info: Path) -> tuple:
    out = []
    for name in ("METADATA", "RECORD", "entry_points.txt", "top_level.txt"):
        try:
            st = os.stat(info / name)
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _read_dist(info: Path) -> Optional[Dist]:
    """A distribution's metadata, read again only when its metadata files changed (an install rewrites them); its source
    hash is always computed afresh, since sources can change under the same metadata."""
    stamp = _stamp(info)
    cached = _READ.get(str(info))
    if cached and cached[0] == stamp:
        dist = cached[1]
        return None if dist is None else Dist(dist.name, dist.version, dist.location, dist.tops, dist.files, dist.typed,
                                             dist.entry_points)
    dist = _parse_dist(info)
    _READ[str(info)] = (stamp, dist)
    return dist


def _parse_dist(info: Path) -> Optional[Dist]:
    try:
        meta = PathDistribution(info)
        name, version = meta.metadata["Name"], meta.version
    except Exception:
        return None
    if not name or not version:
        return None
    location = str(info.parent.resolve())
    files: List[str] = []
    tops = set()
    typed = False
    for entry in meta.files or []:
        parts = Path(str(entry)).parts
        if not parts or parts[0] == ".." or parts[0].endswith((".dist-info", ".egg-info")) or parts[0] == "__pycache__":
            continue
        if parts[0].startswith(("__editable__", "_virtualenv")) or parts[0].endswith(".pth"):
            continue
        if "__pycache__" in parts:
            continue
        top = parts[0]
        for suffix in SOURCE_SUFFIXES:
            if len(parts) == 1 and top.endswith(suffix):
                top = top[:-len(suffix)]
        if len(parts) == 1 and not str(entry).endswith(SOURCE_SUFFIXES):
            continue          # a data file or a compiled module beside the packages
        tops.add(top)
        if str(entry).endswith(SOURCE_SUFFIXES):
            files.append(Path(str(entry)).as_posix())
        if parts[-1] == "py.typed":
            typed = True
    try:
        listed = meta.read_text("top_level.txt") or ""
    except Exception:
        listed = ""
    for line in listed.split():
        if (Path(location) / line).is_dir() or (Path(location) / f"{line}.py").exists():
            tops.add(line)
    try:
        eps = [(ep.group, ep.name, ep.value) for ep in meta.entry_points]
    except Exception:
        eps = []
    return Dist(name, version, location, sorted(tops), sorted(files), typed, sorted(eps))


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


PACKAGE_FOLDER_NAMES = ("site-packages", "dist-packages")


def in_package_folder(path: str, root: str) -> bool:
    """Whether `path`, which is under `root`, sits inside a folder named for installed packages. A virtual environment
    that lives in the project (`.venv/lib/python3.12/site-packages`, the default of uv and `python -m venv`) is under the
    root but is not the workspace's code, while a `src/` from an editable install is."""
    relative = Path(path).relative_to(root).parts if _under(path, root) and path != root else ()
    return any(part in PACKAGE_FOLDER_NAMES for part in relative)


def jedi_typeshed() -> Optional[Path]:
    """The typeshed Jedi ships (stdlib and third-party stubs), found without importing Jedi."""
    for entry in sys.path:
        candidate = Path(entry) / "jedi" / "third_party" / "typeshed"
        if candidate.is_dir():
            return candidate.resolve()
    return None


def jedi_package() -> Optional[Path]:
    """Jedi's own folder, which holds its Django plugin's bundled stubs (`third_party/django-stubs`) and its typeshed."""
    for entry in sys.path:
        candidate = Path(entry) / "jedi" / "__init__.py"
        if candidate.is_file():
            return candidate.parent.resolve()
    return None


class Environment:
    """The distributions on a search path, read from their metadata, and the standard library's folders."""

    def __init__(self, site_dirs: Iterable[str], stdlib_dirs: Iterable[str], python_version: str,
                 root: Optional[Path] = None, preloaded: Optional[Iterable[str]] = None,
                 stdlib_modules: Optional[Iterable[str]] = None) -> None:
        # The top-level names of the environment's standard library, as its own interpreter lists them. Facts follow the
        # environment, never the interpreter that happens to run Context Cloud (`sys.stdlib_module_names` differs by version).
        self.stdlib_modules = frozenset(stdlib_modules if stdlib_modules is not None else _own_stdlib_modules())
        # The top-level modules the interpreter has before a program's own folder is searched (`preloaded`), which a
        # workspace module of the same name never replaces (store.certify, `shadowed`)
        self.preloaded = sorted(set(preloaded) if preloaded is not None else _own_preloaded())
        self.root = str(Path(root).resolve()) if root else None
        # A site dir under the workspace root is workspace code (an editable install's `src/`) unless it is a virtual
        # environment's package folder; the root itself and any folder holding it are never site dirs.
        self.site_dirs = [d for d in dict.fromkeys(str(Path(d).resolve()) for d in site_dirs if d and os.path.isdir(d))
                          if not (self.root and (_under(self.root, d) or (_under(d, self.root) and not in_package_folder(d, self.root))))]
        self.stdlib_dirs = [str(Path(d).resolve()) for d in stdlib_dirs if d and os.path.isdir(d)]
        self.python_version = python_version
        typeshed = jedi_typeshed()
        self.typeshed = str(typeshed) if typeshed else None
        own = jedi_package()
        self.jedi_dir = str(own) if own else None
        self.dists: Dict[str, Dist] = {}
        self._by_top: Dict[str, Dist] = {}
        self._owner: Dict[Tuple[str, str], Dist] = {}
        for folder in self.site_dirs:
            try:
                infos = sorted(e for e in os.listdir(folder) if e.endswith(".dist-info"))
            except OSError:
                continue
            for entry in infos:
                dist = _read_dist(Path(folder) / entry)
                if dist is None or dist.key in self.dists:
                    continue          # the first on the path wins, as for an import
                self.dists[dist.key] = dist
                for top in dist.tops:
                    self._owner.setdefault((dist.location, top), dist)
                    if not top.endswith("-stubs"):
                        self._by_top.setdefault(top, dist)

    # -- where a definition lives
    def dist_of_top(self, top: str) -> Optional[Dist]:
        return self._by_top.get(top)

    def stub_dists(self, module: str) -> List[Dist]:
        return [d for d in self.dists.values() if d.stub_for() == module]

    def place(self, module_path: Optional[str], target: Optional[str]) -> Optional[Tuple[str, str, Optional[str], Optional[str]]]:
        """Where a resolved target lives: None in the workspace, else (kind, distribution, version, source hash)."""
        top = (target or "").split(".", 1)[0]
        if module_path:
            path = str(Path(module_path).resolve())
            if self.root and _under(path, self.root) and not in_package_folder(path, self.root):
                return None
            # typeshed first: Jedi's own folder sits inside a site-packages, and its stubs are not Jedi's code
            if self.typeshed and _under(path, self.typeshed):
                rel = Path(path).relative_to(self.typeshed).parts
                if rel[0] == "stdlib":
                    return ("stdlib", STDLIB, self.python_version, None)
                dist = self._by_top.get(top)
                if dist is not None:
                    return ("package", dist.name, dist.version, dist.source_hash())
                return ("outside", top, None, None)
            # a definition inside Jedi's own folder that is not typeshed (its Django plugin's stubs, whose `_BaseQuerySet` no
            # code defines) is Jedi's, not the environment's: no distribution owns it and no program reaches it
            if self.jedi_dir and _under(path, self.jedi_dir):
                return ("synthetic", "jedi", None, None)
            # the most specific folder holding the path: with an ancestor of the venv on the path (`/work` above
            # `/work/.venv/lib/python3.12/site-packages`) the site-packages folder, not `.venv`, names the package container
            for folder in sorted(self.site_dirs, key=len, reverse=True):
                if _under(path, folder):
                    first = Path(path).relative_to(folder).parts[0]
                    for suffix in SOURCE_SUFFIXES:
                        first = first[:-len(suffix)] if first.endswith(suffix) else first
                    dist = self._owner.get((folder, first)) or self._owner.get((folder, first + "-stubs"))
                    if dist is not None and dist.stub_for():
                        dist = self._by_top.get(dist.stub_for()) or dist
                    if dist is not None:
                        return ("package", dist.name, dist.version, dist.source_hash())
                    return ("outside", first.removesuffix("-stubs"), None, None)
            if any(_under(path, folder) for folder in self.stdlib_dirs):
                return ("stdlib", STDLIB, self.python_version, None)
        if top in self.stdlib_modules or top == "builtins":
            return ("stdlib", STDLIB, self.python_version, None)
        dist = self._by_top.get(top)
        if dist is not None:
            return ("package", dist.name, dist.version, dist.source_hash())
        return ("outside", top, None, None) if top else None

    # -- what the environment declares
    def entry_points(self, group: str) -> List[Tuple[Dist, str, str]]:
        """Every (distribution, entry point name, "module:attr") declared in `group`."""
        return [(dist, name, value) for dist in self.dists.values() for g, name, value in dist.entry_points if g == group]

    def plugins_fingerprint(self) -> str:
        """A hash of every entry point declared in the environment: a new plugin, or one removed, changes it."""
        digest = hashlib.sha256()
        for key in sorted(self.dists):
            dist = self.dists[key]
            digest.update(f"{key}\0{dist.version}\0{json.dumps(dist.entry_points)}\1".encode())
        return digest.hexdigest()[:16]

    def describe(self) -> Dict:
        """What the index stores to check the environment again later without Jedi."""
        return {"site_dirs": self.site_dirs, "stdlib_dirs": self.stdlib_dirs, "python_version": self.python_version,
                "preloaded": self.preloaded, "stdlib_modules": sorted(self.stdlib_modules)}

    @classmethod
    def from_description(cls, described: Dict, root: Optional[Path] = None) -> "Environment":
        return cls(described.get("site_dirs", []), described.get("stdlib_dirs", []), described.get("python_version", ""), root,
                   described.get("preloaded"), described.get("stdlib_modules"))


# What a program's interpreter holds before it searches the program's folder. `python script.py` puts the script's folder
# first on `sys.path`, ahead of the standard library and site-packages, so a workspace `queue.py` is what `import queue`
# runs, though Jedi, which puts the workspace last, reads the standard library's. Three kinds of module are not searched
# for on the path at all and so are never replaced by a workspace file of the same name: those compiled into the
# interpreter (`sys.builtin_module_names`: `sys`, `builtins`, `time`), the frozen ones (`os`, `io`, `abc`, `codecs` since
# 3.11), whose importer comes before the path's, and those already imported while the interpreter started (`sys.modules`
# when the program's first line runs: `os`, `site`, `encodings`, ...). Asked of the environment's own interpreter, from an
# empty folder so nothing of the workspace is imported.
PRELOADED_PROBE = """import sys
names = set(sys.modules) | set(sys.builtin_module_names)
try:
    import _imp
    names |= set(_imp._frozen_module_names())
except Exception:
    pass
print("\\n".join(sorted({name.split(".", 1)[0] for name in names})))
"""


def isolated_sys_path(executable: Optional[str]) -> Optional[List[str]]:
    """The environment's own search path: the interpreter at `executable` asked in isolation (`-I`: no `PYTHONPATH`, no
    user site, no current folder) from an empty folder, so a folder this process happens to have on its path (a test
    harness's code tree) is not a site dir of the project's environment.
    Jedi's `Environment.get_sys_path()` runs the interpreter with this process's variables and reports them. None when
    the interpreter cannot be asked; the caller then takes Jedi's list."""
    import subprocess
    import tempfile
    if not executable:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="cc-syspath-") as empty:
            out = subprocess.run([executable, "-I", "-c", "import sys, json; print(json.dumps(sys.path))"], cwd=empty,
                                 capture_output=True, text=True, timeout=30, check=True).stdout
        paths = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [p for p in paths if isinstance(p, str) and p]


def _own_preloaded() -> List[str]:
    """This interpreter's builtin modules: what is known to be preloaded when the environment's interpreter was not asked."""
    return sorted(set(sys.builtin_module_names) | {"builtins", "sys"})


# The top-level names of the standard library, asked of the environment's own interpreter: `sys.stdlib_module_names`
# (3.10 and later), else the builtin modules and what the standard library's folders hold.
STDLIB_PROBE = """import sys, json
try:
    names = set(sys.stdlib_module_names)
except AttributeError:
    import pkgutil, sysconfig
    names = set(sys.builtin_module_names)
    folders = [p for p in (sysconfig.get_path("stdlib"), sysconfig.get_path("platstdlib")) if p]
    names |= {m.name.split(".", 1)[0] for m in pkgutil.iter_modules(folders)}
print(json.dumps(sorted(names)))
"""


def _own_stdlib_modules() -> List[str]:
    """This interpreter's standard library names: what is known when the environment's interpreter was not asked."""
    return sorted(sys.stdlib_module_names)


def stdlib_modules(executable: Optional[str]) -> List[str]:
    """The standard library's top-level module names of the interpreter at `executable`, asked once per index and stored
    with it (`Environment.describe`), or this interpreter's when it cannot be asked."""
    import subprocess
    import tempfile
    if executable:
        try:
            with tempfile.TemporaryDirectory(prefix="cc-stdlib-") as empty:
                out = subprocess.run([executable, "-I", "-c", STDLIB_PROBE], cwd=empty, capture_output=True, text=True,
                                     timeout=30, check=True).stdout
            names = [n for n in json.loads(out) if isinstance(n, str)]
            if names:
                return sorted(names)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return _own_stdlib_modules()


_EXECUTABLE_OF: Dict[Optional[str], Optional[str]] = {}
_STDLIB_OF: Dict[Optional[str], frozenset] = {}


def environment_executable(environment_path: Optional[str]) -> Optional[str]:
    """The interpreter of the environment at `environment_path` (a virtual environment's folder or its interpreter; None
    for Jedi's default), as Jedi finds it, or None when Jedi cannot read the environment. Kept for the process."""
    if environment_path not in _EXECUTABLE_OF:
        import jedi
        from jedi.api.environment import get_cached_default_environment
        try:
            env = jedi.create_environment(environment_path, safe=False) if environment_path else get_cached_default_environment()
            _EXECUTABLE_OF[environment_path] = getattr(env, "executable", None)
        except Exception:  # noqa: BLE001 - an environment Jedi cannot read
            _EXECUTABLE_OF[environment_path] = None
    return _EXECUTABLE_OF[environment_path]


def environment_stdlib(environment_path: Optional[str]) -> frozenset:
    """The standard library names of the environment at `environment_path`, asked once per process, for code that has no
    index to read them from."""
    if environment_path not in _STDLIB_OF:
        _STDLIB_OF[environment_path] = frozenset(stdlib_modules(environment_executable(environment_path)))
    return _STDLIB_OF[environment_path]


def preloaded_modules(executable: Optional[str]) -> List[str]:
    """The top-level modules the interpreter at `executable` takes from itself, never from a program's folder (see
    PRELOADED_PROBE), or this interpreter's builtin ones when it cannot be asked."""
    import subprocess
    import tempfile
    if executable:
        try:
            with tempfile.TemporaryDirectory(prefix="cc-preloaded-") as empty:
                out = subprocess.run([executable, "-c", PRELOADED_PROBE], cwd=empty, capture_output=True, text=True,
                                     timeout=30, check=True).stdout
            names = {name.strip() for name in out.splitlines() if name.strip().isidentifier()}
            if names:
                return sorted(names | {"builtins", "sys"})
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return _own_preloaded()


def discover(root: Path, environment_path: Optional[str], sys_path: Iterable[str]) -> Dict:
    """The search path the resolver uses, as `Environment` takes it: the environment's site folders and the dependency
    folders given to the indexer, the standard library's folders, and the interpreter's version. This asks Jedi (it may
    start the other interpreter once), so the indexer caches it."""
    import jedi
    from jedi.api.environment import get_cached_default_environment
    env = jedi.create_environment(environment_path, safe=False) if environment_path else get_cached_default_environment()
    paths = isolated_sys_path(getattr(env, "executable", None))
    if paths is None:
        paths = list(env.get_sys_path())
    version = ".".join(str(p) for p in env.version_info[:3])
    site, stdlib = [str(p) for p in sys_path], []
    jedi_dir = str(Path(jedi.__file__).resolve().parent)
    for entry in paths:
        if not entry or not os.path.isdir(entry) or _under(str(Path(entry).resolve()), jedi_dir):
            continue
        if any(part in ("site-packages", "dist-packages") for part in Path(entry).parts):
            site.append(entry)
        elif re.search(r"python\d+(\.\d+)?$|lib-dynload$", entry):
            stdlib.append(entry)
        else:
            site.append(entry)
    return {"site_dirs": site, "stdlib_dirs": stdlib, "python_version": version,
            "preloaded": preloaded_modules(getattr(env, "executable", None)),
            "stdlib_modules": stdlib_modules(getattr(env, "executable", None))}


def changes(db, env: Environment, tier: str = "saved") -> Dict:
    """What changed in the environment since the edges were read, answered from the index and a fresh reading of
    the metadata, without Jedi: the packages whose version or sources differ from what an edge records (and the modules
    they install), the files with standard-library edges read under another Python, the files whose plugin candidates
    were read against other declared plugins, and the modules newly installed (an import waiting for one may now resolve)."""
    previous = {row[0]: json.loads(row[1]) for row in db.execute("SELECT dist, tops FROM environment")}
    changed, tops = set(), set()
    for dist, version, digest in db.execute("SELECT DISTINCT dist, dist_version, dist_hash FROM edges WHERE tier = ? "
                                            "AND outside = 'package' AND dist IS NOT NULL", (tier,)).fetchall():
        current = env.dists.get(canonical(dist))
        if current is None or current.version != version or (digest and current.source_hash() != digest):
            changed.add(dist)
            tops |= set(previous.get(canonical(dist), [])) | set(current.tops if current else [])
    files = {row[0] for row in db.execute("SELECT DISTINCT file FROM edges WHERE tier = ? AND outside = 'stdlib' AND "
                                          "dist_version IS NOT ?", (tier, env.python_version))}
    plugins = env.plugins_fingerprint()
    plugin_files = {row[0] for row in db.execute("SELECT DISTINCT file FROM edges WHERE tier = ? AND via = 'entry_point' "
                                                 "AND dist_hash IS NOT ?", (tier, plugins))}
    known = set().union(*previous.values()) if previous else None
    new_tops = set() if known is None else {top for d in env.dists.values() for top in d.tops
                                            if top not in known and not top.endswith("-stubs")}
    return {"changed": sorted(changed), "tops": sorted(t for t in tops if not t.endswith("-stubs")),
            "files": sorted(files | plugin_files), "plugins_changed": bool(plugin_files), "new_tops": sorted(new_tops)}


def any_change(found: Dict) -> bool:
    return bool(found["changed"] or found["files"] or found["new_tops"])
