"""Runs every exercise of the case under Django, for the tracer (realcode_oracle trace) or by hand."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")

import django

django.setup()

from django.core.management import call_command

call_command("migrate", run_syncdb=True, verbosity=0)

import importlib


def out(tag, value):
    print(tag, value)


for app in ("typed", "installs", "reverse", "metas", "urlmetas"):
    importlib.import_module(f"{app}.exercises").run(out)
