"""An unknown call whose receiver comes from a parameter with no annotation is explained as that, never as code outside
the environment, and its verdict stays unknown."""
import json

import pytest

from contextcloud import cli, receiver_origin

MAIL = '''
def direct(emails):
    return emails.pop()


def loop(emails):
    sanitized = []
    for email in emails:
        if email.strip() == "":
            continue
        sanitized.append(email.strip().lower())
    return sanitized


def subscript(rows):
    return rows[0].strip()


def assigned(rows):
    first = rows
    second = first[1]
    return second.strip()


def comprehension(rows):
    return [row.strip() for row in rows]


def annotated(emails: list[str]):
    return [email.strip() for email in emails]


def defaulted(emails=[], mode="plain"):
    return mode.upper() + emails.pop()


def rebound(emails):
    emails = emails or ["none"]
    return emails.pop()


def outside():
    import missing_package
    return missing_package.run()


def deliver_all(handlers):
    return [handler.deliver() for handler in handlers]


def accented(rows):
    return "é€ü" + rows[0].strip()


class Mailer:
    def deliver(self):
        return "sent"

    def __str__(self):
        return "mailer"

    def send(self, address):
        return address.strip()

    def reset(self):
        return self.queue.clear()
'''


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("mail")
    (root / "mail").mkdir()
    (root / "mail" / "__init__.py").write_text("")
    (root / "mail" / "clean.py").write_text(MAIL)
    index = root / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    return root, index


def unknowns(capsys, index, *extra):
    assert cli.main(["unknowns", "--top", "20", "--json", "--index", str(index), *extra]) == 0
    return json.loads(capsys.readouterr().out)


def flat(report):
    return [(example["caller"].rsplit(".", 1)[-1], example["call"], example["why_unknown"], example["parameter"],
             example["reason"], example["certainty"]) for group in report["reasons"] for example in group["examples"]]


def all_sites(capsys, index):
    """Every unknown call site, read through `calls` of each function, since `unknowns` shows three examples a group."""
    found = {}
    for function in ("direct", "loop", "subscript", "assigned", "comprehension", "annotated", "defaulted", "rebound",
                     "outside", "accented", "Mailer.send", "Mailer.reset"):
        assert cli.main(["calls", f"mail.clean.{function}", "--json", "--index", str(index)]) == 0
        found[function] = json.loads(capsys.readouterr().out)["callees"]
    return found


def unresolved(callees):
    return [c for c in callees if not c["resolved"]]


def test_a_receiver_that_is_a_parameter_is_named_and_stays_unknown(repo, capsys):
    _, index = repo
    sites = all_sites(capsys, index)
    for function, parameter in (("direct", "emails"), ("loop", "emails"), ("subscript", "rows"), ("assigned", "rows"),
                                ("comprehension", "rows")):
        callees = unresolved(sites[function])
        assert callees, function
        for callee in callees:
            assert callee["certainty"] == "unknown" and callee["reason"] == "unresolved", (function, callee)
            assert callee["why_unknown"] == "unannotated_parameter" and callee["parameter"] == parameter, function
    # a method's own first parameter needs no annotation, a later one does
    assert [c["parameter"] for c in unresolved(sites["Mailer.send"])] == ["address"]
    assert [c["why_unknown"] for c in unresolved(sites["Mailer.reset"])] == [None]


def test_every_other_unresolved_call_keeps_the_plain_reading(repo, capsys):
    _, index = repo
    sites = all_sites(capsys, index)
    # the name is assigned again, or the call is on a module that is not installed
    for function in ("rebound", "outside"):
        for callee in sites[function]:
            assert callee["why_unknown"] is None and callee["parameter"] is None, (function, callee)
    assert all(c["why_unknown"] is None for c in sites["defaulted"] if c["name"].startswith("mode"))


def test_an_annotated_parameter_gets_no_note(repo, capsys):
    _, index = repo
    callees = all_sites(capsys, index)["annotated"]
    assert all(c["why_unknown"] is None and c["parameter"] is None for c in callees)
    # the builtin annotation lets the receiver's type be known, so nothing here is an unresolved call on a parameter
    assert not [c for c in callees if c["name"].startswith("email.") and c["certainty"] == "unknown"]


def test_a_default_value_is_said_not_to_bound_the_callers(repo, capsys):
    root, _ = repo
    file = root / "mail" / "clean.py"
    line = next(n for n, text in enumerate(file.read_text().splitlines(), 1) if "emails.pop()" in text
                and "mode" in text)
    col = file.read_text().splitlines()[line - 1].index("pop")
    origin = receiver_origin.unannotated_parameter(str(root), "mail/clean.py", line, col, "mail.clean.defaulted")
    assert origin == {"parameter": "emails", "function": "defaulted", "has_default": True}
    assert "does not bound what callers pass" in receiver_origin.sentence(origin)
    plain = receiver_origin.unannotated_parameter(str(root), "mail/clean.py", 3, col_of(file, 3, "pop"),
                                                  "mail.clean.direct")
    assert plain["has_default"] is False and "default" not in receiver_origin.sentence(plain)


def col_of(file, line, word):
    return file.read_text().splitlines()[line - 1].index(word)


def test_unknowns_groups_them_apart_and_keeps_the_reason_word(repo, capsys):
    _, index = repo
    report = unknowns(capsys, index)
    groups = {(g["reason"], g["why_unknown"]): g for g in report["reasons"]}
    parameter_group = groups[("unresolved", "unannotated_parameter")]
    assert parameter_group["count"] >= 8
    assert "no type annotation" in parameter_group["reason_text"]
    plain = groups.get(("unresolved", None))
    assert plain is not None and "outside the environment" not in plain["reason_text"]
    for example in parameter_group["examples"]:
        assert example["reason"] == "unresolved" and example["parameter"]
    for example in plain["examples"]:
        assert example["why_unknown"] is None and example["parameter"] is None


def test_unknowns_text_has_the_short_heading_and_the_parameter(repo, capsys):
    _, index = repo
    assert cli.main(["unknowns", "--long", "--top", "20", "--index", str(index)]) == 0
    out = capsys.readouterr().out
    assert "unresolved (receiver is an unannotated parameter)" in out
    assert "(parameter emails)" in out
    assert "usually because it lives in code outside" not in out


def test_calls_and_why_say_which_parameter(repo, capsys):
    root, index = repo
    assert cli.main(["calls", "mail.clean.loop", "--long", "--index", str(index)]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "parameter `emails` of `loop`" in out
    file = root / "mail" / "clean.py"
    line = next(n for n, text in enumerate(file.read_text().splitlines(), 1) if "email.strip() == " in text)
    place = f"mail/clean.py:{line}:{col_of(file, line, 'strip')}"
    assert cli.main(["why", place, "--index", str(index)]) == 3
    assert "parameter `emails` of `loop`" in " ".join(capsys.readouterr().out.split())
    assert cli.main(["why", place, "--json", "--index", str(index)]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["certainty"] == "unknown" and report["why_unknown"] == "unannotated_parameter"
    assert report["parameter"] == "emails" and "parameter `emails`" in report["reason_text"]


def test_a_column_after_non_ascii_text_finds_the_call(repo, capsys):
    root, index = repo
    file = root / "mail" / "clean.py"
    line = next(n for n, text in enumerate(file.read_text().splitlines(), 1) if "é€ü" in text)
    # the index counts characters, `ast` counts bytes, and the text before the call holds five bytes more than characters
    col = col_of(file, line, "strip")
    assert len(file.read_text().splitlines()[line - 1][:col].encode()) > col
    origin = receiver_origin.unannotated_parameter(str(root), "mail/clean.py", line, col, "mail.clean.accented")
    assert origin is not None and origin["parameter"] == "rows"
    assert receiver_origin.unannotated_parameter(str(root), "mail/clean.py", line, col + 5, "mail.clean.accented") is None
    callees = unresolved(all_sites(capsys, index)["accented"])
    assert [c["parameter"] for c in callees] == ["rows"]


def test_reaches_says_the_same_about_its_weakest_edge(repo, capsys):
    _, index = repo
    assert cli.main(["reaches", "mail.clean.deliver_all", "--protected", "mail.clean.Mailer.deliver", "--json",
                     "--index", str(index)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["certainty"] == "unknown" and report["reason"] == "unresolved"
    assert report["why_unknown"] == "unannotated_parameter" and report["parameter"] == "handlers"
    assert "parameter `handlers` of `deliver_all`" in report["reason_text"]
    assert cli.main(["reaches", "mail.clean.deliver_all", "--protected", "mail.clean.Mailer.deliver",
                     "--index", str(index)]) == 0
    assert "parameter `handlers` of `deliver_all`" in " ".join(capsys.readouterr().out.split())


def test_reaches_names_the_parameter_of_an_unknown_call_that_may_run_a_function(repo, capsys):
    _, index = repo
    args = ["reaches", "mail.clean.deliver_all", "--protected", "mail.clean.Mailer.__str__", "--index", str(index)]
    assert cli.main([*args, "--json"]) == 0
    run_by = json.loads(capsys.readouterr().out)["reason_witness"]["run_by"]
    assert run_by["kind"] == "unknown_call" and run_by["why_unknown"] == "unannotated_parameter"
    assert run_by["parameter"] == "handlers"
    assert cli.main(args) == 0
    assert "unannotated parameter `handlers`" in " ".join(capsys.readouterr().out.split())


def test_reaches_keeps_the_plain_reading_for_other_unresolved_calls(repo, capsys):
    _, index = repo
    assert cli.main(["reaches", "mail.clean.outside", "--protected", "mail.clean.Mailer.deliver", "--json",
                     "--index", str(index)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["why_unknown"] is None and report["parameter"] is None
