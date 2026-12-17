"""Builds the tables in memory and runs every exercise, the program a tracer runs.

The case needs Django, django-scopes, rules and django-hierarkey in the environment. Index this folder as the root with
that environment's python, trace `run_checks.py` under it with `contextcloud.realcode_oracle trace`, then `compare`:
a certain call that ran another method is a wrong site, and the case holds none."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")

import django

django.setup()

from django.core.management import call_command

call_command("migrate", run_syncdb=True, verbosity=0)

import exercises

exercises.run()
