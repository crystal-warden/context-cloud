"""A module of the standard library that later Pythons removed (`crypt`, gone from `sys.stdlib_module_names` in 3.13)."""
import sys as _sys

try:
    import _crypt
except ModuleNotFoundError:
    if _sys.platform == "win32":
        raise ImportError("not supported on Windows")
    raise ImportError("_crypt was not built")


def crypt(word, salt):
    return _crypt.crypt(word, salt)
