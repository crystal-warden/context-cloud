"""The text of a repository file, as the command in progress should read it.

Every read of repository source goes through here, so a command that asks "as if this file held that text" (`reaches
--overlay`) changes what every pass reads in one place, and writes nothing to the repository. With no overlay in force
`read` is a plain read of the file. An overlay is held only inside `overlaid`, which puts the previous state back when
the block ends, so nothing is left set after the command returns.

Jedi reads the other files of the repository itself, so while an overlay is in force it is handed the same text for those
paths, and the parses made from it are not written to parso's cache on disk. A file that imports an overlaid module then
resolves against the proposed text, and no later process loads that parse for the real file."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, Optional

_held: Dict[str, str] = {}     # the real path of an overlaid file, and the text it is read as


def _key(path) -> str:
    return os.path.realpath(os.fspath(path))


def held(path) -> Optional[str]:
    """The overlaid text of the file at `path`, or None when it is not overlaid (or no overlay is in force)."""
    return _held.get(_key(path)) if _held else None


def text(path, errors: str = "strict") -> str:
    """A repository file's text: the overlaid text when there is one, else the file as the disk holds it (utf-8).
    Raises what `Path.read_text` raises, so a caller keeps the handling it had."""
    found = held(path)
    return found if found is not None else Path(path).read_text(encoding="utf-8", errors=errors)


def data(path) -> bytes:
    """The same file as bytes, for a caller that hashes or parses what it reads."""
    found = held(path)
    return found.encode("utf-8") if found is not None else Path(path).read_bytes()


@contextmanager
def overlaid(repo, texts: Dict[str, str]) -> Iterator[None]:
    """For the block, each repository file in `texts` (a path relative to `repo`) reads as the text given, for this
    module's `text` and `data` and for Jedi. The overlay in force before the block is put back at its end, and the
    parses made from the proposed text are dropped from parso's memory so a later resolution of the real file never
    meets them."""
    from jedi import file_io as jedi_file_io
    from jedi.inference import InferenceState
    from parso import cache, file_io

    root = os.path.realpath(repo)
    added = {_key(Path(root, file)): proposed for file, proposed in texts.items()}
    previous = dict(_held)
    stamp = time.time()     # one modification time for the block, so a parse made in it is reused inside it
    original_parse, original_stamp, original_save = InferenceState.parse_and_get_code, \
        file_io.FileIO.get_last_modified, cache._save_to_file_system

    def parse_overlaid(self, code=None, path=None, use_latest_grammar=False, file_io=None, **kwargs):
        # Jedi finds an imported module in a helper process, which hands back the file's text as the disk holds it
        # (a `KnownContentFileIO`), so the text is put in here, in this process, where the overlay is held.
        target = path if file_io is None else file_io.path
        proposed = held(target) if code is None and target is not None else None
        if proposed is not None:
            file_io = jedi_file_io.KnownContentFileIO(target, proposed.encode("utf-8"))
        return original_parse(self, code=code, path=path, use_latest_grammar=use_latest_grammar, file_io=file_io, **kwargs)

    def stamp_overlaid(self):
        return original_stamp(self) if held(self.path) is None else stamp

    def save_unless_overlaid(hashed_grammar, path, item, cache_path=None):
        if held(path) is None:
            original_save(hashed_grammar, path, item, cache_path=cache_path)

    _held.update(added)
    InferenceState.parse_and_get_code, file_io.FileIO.get_last_modified = parse_overlaid, stamp_overlaid
    cache._save_to_file_system = save_unless_overlaid
    try:
        yield
    finally:
        InferenceState.parse_and_get_code, file_io.FileIO.get_last_modified = original_parse, original_stamp
        cache._save_to_file_system = original_save
        for items in cache.parser_cache.values():
            for path in [path for path in items if path is not None and _key(path) in added]:
                del items[path]
        _held.clear()
        _held.update(previous)
