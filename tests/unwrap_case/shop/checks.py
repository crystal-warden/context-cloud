from unittest import mock

from shop import replaced, views


def run():
    with mock.patch("shop.views.Cfg.shifted", return_value=1):
        with mock.patch.object(views.Cfg, "moved", return_value=2):
            with mock.patch("shop.replaced.Page"), mock.patch("shop.replaced.Plain"):
                return views.patched_classmethods(), replaced.patched_names()
