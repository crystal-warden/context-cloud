"""A caller the map followed by name through an import says so, and keeps 'could not resolve' for the calls it could not follow."""
from contextcloud.journeyman import index, where


def test_a_cached_function_called_through_its_import(tmp_path):
    (tmp_path / "config.py").write_text("from functools import lru_cache\n\n\n@lru_cache\ndef settings():\n    return {}\n")
    (tmp_path / "use.py").write_text("from config import settings\n\n\ndef rate():\n    return settings()\n")
    (tmp_path / "via_module.py").write_text("import config\n\n\ndef rate():\n    return config.settings()\n")
    (tmp_path / "loose.py").write_text("def rate(settings):\n    return settings()\n")
    index(tmp_path)
    sites = {s["file"]: s for s in where(tmp_path, "config.settings")["calledFrom"]}
    assert sites["use.py"]["note"] == "followed by name through `from config import settings`"
    assert sites["via_module.py"]["note"] == "followed by name through `import config`"
    assert "could not resolve" in sites["loose.py"]["note"]
    assert sites["use.py"]["certainty"] != "semantic" and sites["via_module.py"]["certainty"] != "semantic"  # by name, not resolved
