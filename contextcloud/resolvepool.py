"""Files resolved in parallel processes: a save's dependents, and the files of a full index.

The files a save reads again are independent of each other given the disk: Jedi resolves each from its own text against
the other files as they are on disk, and none of them reads the index. So they can be resolved in other processes, each
with its own Jedi, and their facts written by the one process that owns the index, in the order the sequential loop
would write them. The workers never open the index.

A worker keeps its Jedi and parso caches between files, as one process resolving them in turn does, and forgets them
when a new sync starts (a `generation`), as `sync_saved` does: a file saved twice inside one clock tick must not be read
as one. The environment the parent read for the sync travels with each task, so a worker places a target outside the
workspace exactly as the parent would.

The pool is shared by every indexer in the process, started on first use with the spawn method (the live path's worker
has threads, which fork does not copy safely), and warmed before it is used: Jedi's first resolution in a process costs
about a second. When it cannot start, or a worker dies, the caller resolves in its own process, so a pool is only ever
a speed, never a condition of the answer.
"""
from __future__ import annotations

import atexit
import gc
import hashlib
import multiprocessing
import os
import pickle
import sys
import threading
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

# A worker holds a few hundred megabytes of Jedi state (measured on the 1,770-file corpus: 505 MB the largest of 16, about
# 465 MB on average). The dependents of one save gain little past a handful of workers (the heaviest file sets the time),
# but a full index of hundreds of files keeps scaling to 16 (1,770 files: 1,365 s on one core, 193 s with 16 workers), so
# the ceiling is 16 and `auto_workers` lowers it to what the machine's memory allows.
MAX_WORKERS = 16
WORKER_RSS_MB = 550          # a worker's memory, from the measurement above with some room
MEMORY_SHARE = 0.5           # the pool may take this share of the memory that is available when it is sized
FALLBACK_WORKERS = 4         # when the available memory cannot be read
# A sync that resolves at least this many files starts a pool by itself when nothing chose a worker count: a pool takes
# about 3 s to start and warm; measured on the stdlib, a pool of 16 already beats one process at 30 files (2.9 s against
# 7.3 s), and at 200 files it takes 11 s against 47 s. 200 leaves small and light workspaces in-process.
AUTO_POOL_FILES = 200
START_TIMEOUT = 60.0

Config = Tuple[str, tuple, Optional[str], Optional[int], tuple]   # root, sys_path, environment_path, max_file_bytes, link resolver names


def available_memory() -> Optional[int]:
    """Bytes of memory a new process could use now (Linux MemAvailable; macOS free, inactive and speculative pages;
    Windows ullAvailPhys), or None when this machine will not say."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo") as fh:
                for line in fh:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
        elif sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
            size = int(out.split("page size of ")[1].split()[0])
            pages = {key: int(value.strip().rstrip(".")) for key, value in
                     (line.rsplit(":", 1) for line in out.splitlines()[1:] if ":" in line)}
            return size * sum(pages.get(key, 0) for key in ("Pages free", "Pages inactive", "Pages speculative"))
        elif sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                           [(name, ctypes.c_ulonglong) for name in
                            ("total", "avail", "total_page", "avail_page", "total_virtual", "avail_virtual", "ext")]
            status = Status()
            status.length = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.avail)
    except Exception:
        pass
    return None


def auto_workers(available: Optional[int] = None) -> int:
    """A pool sized to the machine: one worker per core beyond two (the editor and the index's own process), at most
    MAX_WORKERS, and no more than MEMORY_SHARE of the available memory holds at WORKER_RSS_MB each (FALLBACK_WORKERS
    when the memory cannot be read); 0 (no pool) on a machine with two cores or fewer or with memory for fewer than two."""
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    n = min(MAX_WORKERS, cores - 2)
    free = available_memory() if available is None else available
    n = min(n, FALLBACK_WORKERS) if free is None else min(n, int(free * MEMORY_SHARE // (WORKER_RSS_MB << 20)))
    return n if n >= 2 else 0


# -- inside a worker
_indexers: Dict[Config, object] = {}
_generation: Optional[tuple] = None
_env: Optional[object] = None


def _init(ready, last_full: int) -> None:
    """Load Jedi's machinery once, before any file waits on it, then keep what was loaded out of the collector's walks;
    and wait for every other worker to have done the same, so the first task any worker answers means all are warm."""
    from contextcloud.semantic import Resolver
    root = Path(os.getcwd())
    try:
        Resolver(root, root / "__warm__.py", "import os\nos.path.join('a', 'b')\n").value(2, 8)
    except Exception:
        pass
    global _generation
    # what this worker parsed while warming was read under the environment as of the parent's last full forget
    _generation = (os.getppid(), 0, last_full)
    gc.collect()
    gc.freeze()
    ready.wait(START_TIMEOUT)


def _parent_last_full() -> int:
    from contextcloud.indexer import _last_full
    return _last_full[0]


def _ping() -> int:
    return os.getpid()


def _facts(config: Config, generation: tuple, env_blob: bytes, modules: List[str], file: str, tier: str,
           text: Optional[str]) -> tuple:
    """One file's facts as `Indexer.facts_and_reaches` gives them, with its text's hash and code shape; None in place of
    them when the file is not read (gone, a link, over the size cap)."""
    global _generation, _env
    from contextcloud.indexer import Indexer, _forget_cached_parses, code_shape
    if generation != _generation:
        # (process, sync, the last sync that forgot everything): this worker keeps the parses outside the workspace only
        # when it has forgotten everything since the parent last did, else it forgets everything now
        root, sys_path = config[0], config[1]
        kept = _generation is not None and _generation[0] == generation[0] and _generation[2] == generation[2]
        _forget_cached_parses((Path(root), *map(Path, sys_path)) if kept else ())
        _env = pickle.loads(env_blob)
        _generation = generation
    indexer = _indexers.get(config)
    if indexer is None:
        root, sys_path, environment_path, max_file_bytes, link_resolvers = config
        indexer = _indexers[config] = Indexer(Path(root), None, sys_path=sys_path, environment_path=environment_path,
                                              max_file_bytes=max_file_bytes, link_resolvers=link_resolvers)
    indexer.env = _env
    if text is None:
        text = indexer._read(file)
        if text is None:
            return file, None
    facts = indexer.facts_and_reaches(file, text, tier, modules=modules)
    return file, (hashlib.sha256(text.encode()).hexdigest(), code_shape(text), facts)


# -- in the index's process
class Pool:
    def __init__(self, workers: int) -> None:
        self.workers = workers
        self.executor: Optional[ProcessPoolExecutor] = None
        self.broken = False
        self.pids: List[int] = []

    def start(self) -> bool:
        if self.executor is not None:
            return True
        if self.broken:
            return False
        executor = None
        try:
            context = multiprocessing.get_context("spawn")
            ready = context.Barrier(self.workers)
            executor = ProcessPoolExecutor(self.workers, mp_context=context, initializer=_init,
                                           initargs=(ready, _parent_last_full()))
            # Submitted together, the pings make the executor start every worker now; each warms Jedi and waits at the
            # barrier for the rest, so the pings are answered once all of them are ready.
            pings = [executor.submit(_ping) for _ in range(self.workers)]
            for ping in pings:
                ping.result(timeout=2 * START_TIMEOUT)
            self.pids = sorted(getattr(executor, "_processes", None) or {})
        except Exception:
            self.broken = True
            if executor is not None:
                executor.shutdown(wait=False, cancel_futures=True)
            return False
        self.executor = executor
        return True

    def submit(self, config: Config, generation: tuple, env, modules: List[str], files: List[str], tier: str,
               texts: Optional[Dict[str, str]] = None) -> Optional[list]:
        """Futures of each file's facts, in the order given, or None when the pool cannot take them."""
        if not self.start():
            return None
        env_blob = pickle.dumps(env)
        try:
            return [(file, self.executor.submit(_facts, config, generation, env_blob, modules, file, tier,
                                                (texts or {}).get(file)))
                    for file in files]
        except Exception:
            self.fail()
            return None

    def fail(self) -> None:
        """A worker died or the pool stopped taking work: it is not used again in this process."""
        self.broken = True
        executor, self.executor = self.executor, None
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def close(self) -> None:
        executor, self.executor = self.executor, None
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)


_pool: Optional[Pool] = None
_lock = threading.Lock()


def shared(workers: int) -> Optional[Pool]:
    """The process's pool, started with `workers` processes the first time it is asked for."""
    global _pool
    if workers < 2:
        return None
    with _lock:
        if _pool is None:
            _pool = Pool(workers)
            atexit.register(_pool.close)
        return None if _pool.broken else _pool


def results(futures: list, compute) -> Iterator[tuple]:
    """Each file's (file, result) in the order submitted; a file the pool could not resolve (a worker died, or the call
    failed there) is resolved by `compute(file)` in this process instead, which gives the sequential answer or raises
    what the sequential loop would."""
    pool = _pool
    for file, future in futures:
        try:
            yield future.result()
        except Exception:
            if pool is not None:
                pool.fail()
            yield file, compute(file)
