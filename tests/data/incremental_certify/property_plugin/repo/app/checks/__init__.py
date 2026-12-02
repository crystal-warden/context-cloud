import importlib


def load_check(name):
    return importlib.import_module(f"app.checks.{name}")
