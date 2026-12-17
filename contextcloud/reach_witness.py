"""The concrete witness behind a forward `reaches` answer that reads `unknown` for `function_value` or `special_method`.

The walk decides these two reasons from the shape of its closure, not from one call edge, so it keeps no edge for them.
This module reads the witness back out of the walk's parent links: the function that hands a function on as a value (or
the implicitly run function that reaches protected code), the place it does so, and a call of outside code or a call
the index cannot follow that may run it. It also lists where the function asked about uses the protected set directly,
which is a separate fact from the unknown and is shown first."""
from __future__ import annotations

from contextcloud import receiver_origin, sourcetext
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

REASON_FUNCTION_VALUE = "function_value"
REASON_SPECIAL_METHOD = "special_method"

BUILDERS = ("__init__", "__new__")

# What the language does that runs a special method, by name. A name not listed reads as a plain use.
OCCASIONS = {"__str__": "formats", "__repr__": "formats", "__format__": "formats", "__eq__": "compares",
             "__ne__": "compares", "__lt__": "compares", "__le__": "compares", "__gt__": "compares",
             "__ge__": "compares", "__hash__": "hashes", "__bool__": "tests the truth of", "__len__": "tests the truth of",
             "__iter__": "iterates", "__next__": "iterates", "__enter__": "enters a with block over",
             "__exit__": "leaves a with block over", "__init__": "builds", "__new__": "builds",
             "__call__": "calls", "__getitem__": "indexes", "__contains__": "tests membership in"}


def _place(at: Optional[str]) -> Optional[Dict]:
    """`file:line:col` as {file, line, col}, or None when the edge carries no place."""
    if not at:
        return None
    parts = at.rsplit(":", 2)
    if len(parts) == 3 and parts[1].isdigit():
        return {"file": parts[0], "line": int(parts[1]), "col": int(parts[2]) if parts[2].isdigit() else None}
    return None


def edges_to(parent: Dict[str, Optional[tuple]], node: str) -> List[Dict]:
    """The edges of the walk from its start to `node`, each as {caller, call, evidence}, nearest the start first."""
    edges: List[Dict] = []
    seen = set()
    while parent.get(node) is not None and node not in seen:
        seen.add(node)
        caller, evidence = parent[node]
        edges.append({"caller": caller, "call": node, "evidence": evidence})
        node = caller
    edges.reverse()
    return edges


def _outside_place(own: set, outside_calls: Iterable[Dict], unknown_calls: Iterable[Dict]) -> Optional[Dict]:
    """The first call in the function's own reach that outside code, or a call the index cannot follow, may run a
    function through: a call of outside code if there is one, else an unknown call."""
    def first(calls: Iterable[Dict], kind: str) -> Optional[Dict]:
        mine = [c for c in calls if c["caller"] in own]
        if not mine:
            return None
        pick = min(mine, key=lambda c: (c["file"], c["line"], c["col"] if c["col"] is not None else -1))
        return {"kind": kind, "caller": pick["caller"], "call": pick["name"], "file": pick["file"],
                "line": pick["line"], "col": pick["col"]}
    return first(outside_calls, "outside_call") or first(unknown_calls, "unknown_call")


def _receiver_of(via: Optional[Dict], function: str, value: Optional[str], handed: Optional[str],
                 at: Optional[Dict]) -> bool:
    """Whether the class read at `at` is only the receiver of the outside call's attribute chain (`Topic` in
    `Topic.objects.get(...)`), not a value handed on: the walk read the name where the call's own text starts."""
    if not (via and at and value and handed and handed.rsplit(".", 1)[-1] in BUILDERS and via["kind"] == "outside_call"
            and via["caller"] == function and via["call"].startswith(value + ".") and via["col"] is not None
            and at["col"] is not None and (via["file"], via["line"]) == (at["file"], at["line"])):
        return False
    # the call is placed at its last attribute, so a plain dotted text starts where the receiver name starts; a text
    # with a call or a space inside is not read, and keeps the plainer sentence
    call = via["call"]
    return re.fullmatch(r"[\w.]+", call) is not None and at["col"] + len(call) - len(call.rsplit(".", 1)[-1]) == via["col"]


def witness(reason: str, parent: Dict[str, Optional[tuple]], reached: List[str], own: set,
            outside_calls: Iterable[Dict], unknown_calls: Iterable[Dict]) -> Optional[Dict]:
    """The witness for `reason`, given the protected functions the walk reached (`reached`, in the closure by that
    reason), or None when no link back survives."""
    # the nearest first: a protected special method that is itself run unnamed, `__init__` and `__new__` last, since
    # every class has them and they say least about why it is run
    for target in sorted(reached, key=lambda n: (len(edges_to(parent, n)), n.rsplit(".", 1)[-1] in BUILDERS, n)):
        edges = edges_to(parent, target)
        base = {"reason": reason, "target": target, "path": ([edges[0]["caller"]] + [e["call"] for e in edges]
                                                             if edges else [target]),
                "via": _outside_place(own, outside_calls, unknown_calls)}
        if reason == REASON_FUNCTION_VALUE:
            handed = [e for e in edges if (e["evidence"] or {}).get("by") == "function value"]
            if not handed:
                continue
            edge = handed[-1]
            evidence = edge["evidence"]
            at = _place(evidence.get("at"))
            role = "receiver" if _receiver_of(base["via"], edge["caller"], evidence.get("value"), edge["call"], at) \
                else "value"
            return dict(base, function=edge["caller"], value=evidence.get("value"), handed=edge["call"], at=at,
                        role=role)
        # the walk starts the implicit functions as roots, so the first node of the path is the one that runs unnamed
        return dict(base, function=base["path"][0], value=None, handed=None, at=None, role=None)
    return None


def direct_uses(function: str, edges: Iterable[tuple], covered, unknown_calls: Iterable[Dict], pattern,
                repo: Optional[str]) -> List[Dict]:
    """Where `function` itself names the protected set: an edge of the walk out of it into protected code (a protected
    class read as a value, a call the walk resolved) and an unresolved call of it whose text names a protected name.
    Each is {file, line, col, text, what}; `text` is the source line."""
    found: Dict[Tuple[str, int, Optional[int]], Dict] = {}
    for callee, _, evidence in edges:
        place = _place((evidence or {}).get("at"))
        if place and covered(callee):
            found.setdefault((place["file"], place["line"], place["col"]), dict(place, what=callee))
    for site in unknown_calls:
        if site["caller"] == function and pattern.search(site["text"]):
            found.setdefault((site["file"], site["line"], site["col"]),
                             {"file": site["file"], "line": site["line"], "col": site["col"], "what": site["name"]})
    lines: Dict[str, List[str]] = {}
    out = []
    for key in sorted(found, key=lambda k: (k[0], k[1], k[2] if k[2] is not None else -1)):
        entry = found[key]
        if entry["file"] not in lines:
            try:
                lines[entry["file"]] = sourcetext.text(Path(repo, entry["file"])).splitlines() if repo else []
            except (OSError, ValueError):
                lines[entry["file"]] = []
        source = lines[entry["file"]]
        text = source[entry["line"] - 1].strip() if 0 < entry["line"] <= len(source) else ""
        out.append(dict(entry, text=text))
    return out


FORWARD_SPECIAL_METHOD = ("A function of the reach may be run without being named, as a special method (an operator, a "
                          "format, a truth test, a with, an iteration, a constructor) or as a decorated function or its "
                          "decorator, and one of those is or reaches protected code.")


def _unfollowed(via: Dict) -> str:
    """A call the index cannot follow, with the parameter its receiver comes from when receiver_origin names one."""
    origin = via.get("origin")
    return "a call the index cannot follow" + (f", whose receiver is the unannotated parameter `{origin['parameter']}`"
                                              if origin else "")


def _occasion(found: Dict, place) -> str:
    """The outside call that may run the function, as a noun phrase (empty when none is named)."""
    via = found["via"]
    if via is None:
        return ""
    kind = "a call to outside code" if via["kind"] == "outside_call" else _unfollowed(via)
    return f"{via['call']} at {place(via)}, {kind}"


def sentence(found: Optional[Dict], short, place) -> str:
    """One plain sentence for a witness. `short` shortens a dotted name and `place` renders a file and line."""
    if found is None:
        return ""
    occasion = _occasion(found, place)
    if found["reason"] == REASON_FUNCTION_VALUE:
        value = found["value"] or short(found["handed"])
        if found.get("role") == "receiver":
            return (f"{found['via']['call']}, outside code, may build {value} objects, so {short(found['handed'])} may "
                    f"run ({place(found['at'])}).")
        verb = "is" if found["handed"] == found["target"] else "reaches"
        who = (f"It may be run by {occasion}." if occasion
               else "Outside code or a call the index cannot follow may run it.")
        return f"{short(found['function'])} hands on {value} as a value at {place(found['at'])}, which {verb} protected code. {who}"
    lead = short(found["function"])
    reaches = "" if found["function"] == found["target"] else f", and it reaches {short(found['target'])}"
    doing = OCCASIONS.get(found["function"].rsplit(".", 1)[-1], "uses")
    when = occasion or "outside code or a call the index cannot follow"
    return f"{lead} may run without being named{reaches}, for example when {when}{',' if occasion else ''} {doing} an object."


def long_lines(found: Optional[Dict], short, place) -> List[str]:
    """The witness as labelled lines for --long."""
    if found is None:
        return []
    lines = [f"function: {short(found['function'])}"]
    if found["reason"] == REASON_FUNCTION_VALUE:
        label = "class built by outside code" if found.get("role") == "receiver" else "value handed on"
        lines += [f"{label}: {found['value']} ({short(found['handed'])})", f"handed at: {place(found['at'])}"]
    lines.append("path: " + " -> ".join(short(n) for n in found["path"]))
    via = found["via"]
    lines.append("may be run by: " + (f"{via['call']} at {place(via)} in {short(via['caller'])} "
                                      f"({'a call of outside code' if via['kind'] == 'outside_call' else _unfollowed(via)})"
                                      if via else "outside code or a call the index cannot follow (none is named)"))
    return lines


def json_witness(found: Optional[Dict]) -> Optional[Dict]:
    """The witness as the `reason_witness` object of the JSON output."""
    if found is None:
        return None
    via = found["via"]
    return {"reason": found["reason"], "function": found["function"], "value": found["value"],
            "handed": found["handed"], "at": found["at"], "role": found.get("role"), "target": found["target"], "path": found["path"],
            "run_by": ({"kind": via["kind"], "caller": via["caller"], "call": via["call"], "file": via["file"],
                        "line": via["line"], "col": via["col"],
                        **receiver_origin.fields(via.get("origin"))} if via else None)}
