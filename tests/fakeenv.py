"""Installed distributions written by hand into a folder the indexer is told is a site-packages: the package's files and
its `.dist-info` (METADATA, RECORD, top_level.txt, entry_points.txt), which is all `importlib.metadata` reads."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, Optional


def install(site: Path, name: str, version: str, files: Dict[str, str], typed: bool = False,
            entry_points: Optional[Dict[str, Dict[str, str]]] = None) -> Path:
    """Write the distribution `name` at `version` into `site`, replacing any version already there (an upgrade).
    `files` maps a path under site-packages to its text; `typed` adds `py.typed` to each top-level package;
    `entry_points` is {group: {entry point name: "module:attr"}}."""
    site.mkdir(parents=True, exist_ok=True)
    uninstall(site, name)
    files = dict(files)
    tops = sorted({path.split("/", 1)[0].removesuffix(".py").removesuffix(".pyi") for path in files})
    if typed:
        for top in tops:
            if any(path.startswith(top + "/") for path in files):
                files[f"{top}/py.typed"] = ""
    for path, text in files.items():
        target = site / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    (info / "top_level.txt").write_text("".join(f"{top}\n" for top in tops if not top.endswith("-stubs")))
    record = [f"{path},," for path in sorted(files)] + [f"{info.name}/{f},," for f in ("METADATA", "RECORD", "top_level.txt")]
    if entry_points:
        (info / "entry_points.txt").write_text("".join(
            f"[{group}]\n" + "".join(f"{ep} = {value}\n" for ep, value in eps.items()) + "\n"
            for group, eps in entry_points.items()))
        record.append(f"{info.name}/entry_points.txt,,")
    (info / "RECORD").write_text("\n".join(record) + "\n")
    return info


def uninstall(site: Path, name: str) -> None:
    """Remove every installed version of `name`, with the files its RECORD lists."""
    for info in site.glob(f"{name.replace('-', '_')}-*.dist-info"):
        for line in (info / "RECORD").read_text().splitlines():
            path = site / line.split(",", 1)[0]
            if path.is_file() and info not in path.parents:
                path.unlink()
        shutil.rmtree(info)
    for folder in sorted((p for p in site.iterdir() if p.is_dir()), reverse=True):
        if not any(folder.rglob("*.py*")) and not folder.name.endswith(".dist-info"):
            shutil.rmtree(folder, ignore_errors=True)
