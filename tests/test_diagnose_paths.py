"""A traceback's paths, read as workspace paths on every platform."""
from contextcloud.diagnose import from_python_output, relative_to_root


def test_windows_paths_are_the_workspace_files_they_name():
    root = r"C:\Users\learner\AppData\Roaming\jm\workspaces\python"
    assert relative_to_root(r"C:\Users\learner\AppData\Roaming\jm\workspaces\python\qdesk\rules.py", root) == "qdesk/rules.py"
    assert relative_to_root(r"c:\users\learner\appdata\roaming\jm\workspaces\python\typo.py", root) == "typo.py"
    assert relative_to_root(r"C:\Users\learner\AppData\Local\Programs\Python\Lib\pdb.py", root) is None


def test_posix_paths_stay_case_sensitive():
    root = "/Users/learner/ws"
    assert relative_to_root("/Users/learner/ws/desk.py", root) == "desk.py"
    assert relative_to_root("/users/learner/ws/desk.py", root) is None
    assert relative_to_root("/usr/lib/python3.14/runpy.py", root) is None


def test_a_windows_traceback_has_its_workspace_frames():
    root = r"C:\ws\python"
    text = ('Traceback (most recent call last):\n'
            '  File "C:\\ws\\python\\typo.py", line 6, in <module>\n    print(main())\n'
            '  File "C:\\ws\\python\\typo.py", line 3, in main\n    return sum(untis)\n'
            "NameError: name 'untis' is not defined. Did you mean: 'units'?\n")
    event = from_python_output(text, type("R", (), {"resolve": lambda self: root})())
    assert [(f["file"], f["line"]) for f in event["frames"]] == [("typo.py", 6), ("typo.py", 3)]
    assert event["error"]["kind"] == "NameError"
