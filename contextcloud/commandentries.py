"""The methods Django runs for an installed app without a call statement: a management command and `AppConfig.ready`.

**A management command.** `manage.py <name>` finds `<app>/management/commands/<name>.py` for each installed app, imports it and
builds its `Command` class, a `BaseCommand`. Django then runs `add_arguments` while it builds the parser and `handle` when the
arguments parse. A `management_command` row is written for each of those two methods that a workspace `Command` binds, with the
command's file name as `pattern`, when the file sits under an app that INSTALLED_APPS names (the entry itself, or the `name` of the
AppConfig class the entry names). A command of an app that no settings module lists is left out, since Django never finds it.

**`AppConfig.ready`.** Django builds the AppConfig of each installed app and calls `ready()` once while it loads the apps.
An `app_ready` row is written for each entry of INSTALLED_APPS whose config class (`getmodel.config_of_entry`, which reads the
entry's class or its `apps` module the way Django does) is a workspace class that binds `ready`, with the entry as `pattern`.
An entry whose config cannot be read, or that two config classes claim, is left out.

Both are likely and never certain: the text shows Django would call the method when the command runs or the apps load, and does not
show that anyone runs the command.
"""
from __future__ import annotations

from typing import List, Set

from contextcloud import getmodel
from contextcloud.entryreading import COMMAND, Reading, row

COMMAND_METHODS = ("add_arguments", "handle")
COMMANDS_FOLDER = ".management.commands."


def read(reading: Reading) -> List[dict]:
    apps = _app_names(reading)
    return _commands(reading, apps) + _ready(reading)


def _app_names(reading: Reading) -> Set[str]:
    """The names of the installed apps: for each INSTALLED_APPS string, the AppConfig's `name` when the string names a config
    class or the app has one, else the string."""
    names: Set[str] = set()
    for entry in reading.installed:
        try:
            names.add(getmodel.app_of_entry(reading.outside, entry)[0])
        except (getmodel._NoEval, RecursionError):
            names.add(entry)
        names.add(entry)
    return names


def _commands(reading: Reading, apps: Set[str]) -> List[dict]:
    rows = []
    for cls, file, module, node in reading.classes_below((COMMAND,)):
        app, found, name = module.partition(COMMANDS_FOLDER)
        if not found or "." in name or cls != f"{module}.Command" or app not in apps:
            continue
        for method in COMMAND_METHODS:
            body = reading.own_method(cls, node, method)
            if body is not None:
                rows.append(row(file, module, body.lineno, "management_command", method, f"{cls}.{method}", name))
    return rows


def _ready(reading: Reading) -> List[dict]:
    rows = []
    for entry in sorted(set(reading.installed)):
        try:
            config = getmodel.config_of_entry(reading.outside, entry)
        except (getmodel._NoEval, RecursionError):
            continue
        if config is None:
            continue
        module, node = config
        cls = f"{module}.{node.name}"
        file = reading.class_file(cls)
        body = reading.own_method(cls, node, "ready") if file is not None else None
        if body is not None:
            rows.append(row(file, module, body.lineno, "app_ready", "ready", f"{cls}.ready", entry))
    return rows
