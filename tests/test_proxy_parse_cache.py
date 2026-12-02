"""The live proxy must not forget Jedi's and parso's parses while another thread is resolving.

The proxy's resolution thread forgets every cached parse before it resolves a buffer, so two saves inside one clock tick
are not read as one. Jedi still holds the modules a resolution in progress has read, and the next name it looks up in a
module whose parse was forgotten fails inside Jedi with `KeyError` (`get_parso_cache_node`), the class of loss the parso
fix removed for a full index (`semantic._keep_parse`, `_collect_parses`). Here one thread resolves `app.py` of the parse
cache case and stops after its first call; the proxy's resolution of a buffer runs on another thread; the first thread
goes on once the proxy has forgotten its parses (or, when the forgetting waits for it, once it is clear the proxy is not
going to forget them now).
"""
import shutil
import threading
from pathlib import Path

from contextcloud import indexer as indexer_module
from contextcloud.indexer import Indexer
from contextcloud.lsp_proxy import Document, Worker
from contextcloud.semantic import Resolver
from contextcloud.store import Store

CASE = Path(__file__).parent / "parse_cache_case" / "repo"
SITES = [(7, 18, "alpha.one"), (8, 18, "beta.two"), (9, 18, "gamma.three"), (10, 42, "alpha.one")]
WAIT = 2.0     # how long the resolving thread gives the proxy to forget before taking it that the proxy waits for it


def proxy_worker(root: Path, store: Store) -> Worker:
    """The proxy's worker as far as its resolution of a buffer needs: its documents, its lock and its indexer."""
    worker = Worker.__new__(Worker)
    worker.lock = threading.Lock()
    worker.slow_store = store
    worker.slow = Indexer(root, store)
    worker.docs = {}
    return worker


def test_the_proxy_does_not_forget_parses_a_resolution_on_another_thread_still_reads(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    shutil.copytree(CASE, root)
    store = Store(tmp_path / "index.sqlite")      # its connection may be used from any thread, as the proxy's is
    worker = proxy_worker(root, store)
    worker.slow.index_all()
    store.db.commit()
    text = (root / "app.py").read_text()
    worker.docs["app.py"] = Document("app.py", text + "\n", 2)

    first_resolved, forgotten = threading.Event(), threading.Event()
    real_forget = indexer_module._forget_cached_parses

    def forget(*args, **kwargs):
        real_forget(*args, **kwargs)
        forgotten.set()

    monkeypatch.setattr(indexer_module, "_forget_cached_parses", forget)
    answers, failures, errors = [], [], []

    def resolve_elsewhere():
        try:
            resolver = Resolver(root, root / "app.py", text)
            answers.append(resolver.value(*SITES[0][:2]).target)
            first_resolved.set()
            forgotten.wait(WAIT)
            answers.extend(resolver.value(line, col).target for line, col, _ in SITES[1:])
            failures.append((resolver.failures, resolver.failure))
        except BaseException as error:      # pragma: no cover - reported below
            errors.append(error)
            first_resolved.set()

    def proxy_resolves():
        try:
            first_resolved.wait()
            worker._resolve("app.py")
        except BaseException as error:      # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=resolve_elsewhere), threading.Thread(target=proxy_resolves)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert failures == [(0, None)]
    assert answers == [target for _, _, target in SITES]
    # and the proxy's own resolution, once it could forget, read the buffer in full
    assert forgotten.is_set()
    resolved = store.db.execute("SELECT line, raw_target FROM edges WHERE tier = 'working' AND file = 'app.py' AND "
                                "kind = 'calls' ORDER BY line, col").fetchall()
    assert resolved == [(line, target) for line, _, target in SITES]
    assert store.db.execute("SELECT resolver_errors FROM files WHERE tier = 'working' AND file = 'app.py'").fetchone() == (0,)
    store.close()
