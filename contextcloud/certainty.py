"""One certainty domain for every analysis on the spine.

One domain, three ranks with one order, and one rule: a derived fact is never more certain than its weakest input.
Every analysis's own words are views over the domain, read and written here only:

  certain, likely, unknown          value flow (value_calls, vf_values), the spine's own words
  semantic, heuristic, unknown      the call graph's resolutions (edges.resolution)
  confirmed, candidate, unknown     format contracts' claims (contextcloud/formats)
  affected, under_investigation     reachability verdicts for a path found; not_affected is the absence of a path
                                    shown complete, which is not a rank of a path

`REASONS` is the one table of why a fact is not certain: value flow's reasons, then the call graph's rules (store.RULES).
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional

CERTAIN, LIKELY, UNKNOWN = 3, 2, 1
NONE = 0                 # no fact at all (no path, no call): below every rank

NAMES = {CERTAIN: "certain", LIKELY: "likely", UNKNOWN: "unknown"}

VOCABULARIES: Dict[str, Dict[int, str]] = {
    "value": {CERTAIN: "certain", LIKELY: "likely", UNKNOWN: "unknown"},
    "call graph": {CERTAIN: "semantic", LIKELY: "heuristic", UNKNOWN: "unknown"},
    "formats": {CERTAIN: "confirmed", LIKELY: "candidate", UNKNOWN: "unknown"},
    "reachability": {CERTAIN: "affected", LIKELY: "under_investigation", UNKNOWN: "under_investigation"},
}
_RANK = {word: rank for vocabulary in ("value", "call graph", "formats") for rank, word in VOCABULARIES[vocabulary].items()}

# why a fact is not certain: value flow's reasons (valueflow.py), in the order the weakest one is reported
REASONS = (
    "outside_code",          # the value comes from, or was handed to, code outside the project
    "computed_attribute",    # getattr or setattr with a computed name
    "unpacking",             # *args or **kwargs
    "computed_index",        # an index that is not a constant
    "rebound_global",        # a module name or attribute rebound elsewhere (global, an attribute write, a patch)
    "eval_exec",             # eval, exec, locals(), vars() or globals() in the scope
    "uncertified_edge",      # a call Context Cloud did not certify, or one value flow could not resolve
    "attribute_elsewhere",   # an attribute of self stored outside its class, or by more than one class
    "class_value",           # a class, or an instance, may be what is called
    "not_followed",          # a flow outside the design's list (iteration, an attribute of another object, ...)
    "container_stores",      # likely: a container indexed by a constant, with more than one store
)
ORDER = {reason: i for i, reason in enumerate(REASONS)}


def rank(word: Optional[str]) -> int:
    """The rank a word of any vocabulary stands for; anything else is unknown."""
    return _RANK.get(word or "", UNKNOWN)


def word(value: int, vocabulary: str = "value") -> str:
    """The word a vocabulary uses for a rank (a view over the one domain)."""
    return VOCABULARIES[vocabulary].get(value, "unknown")


def weakest(ranks: Iterable[int]) -> int:
    """A derivation's rank: its weakest input's (a path is never more certain than its weakest edge)."""
    found = [r for r in ranks]
    return min(found) if found else CERTAIN


def strongest(ranks: Iterable[int]) -> int:
    """Of several derivations of the same fact, the best one counts."""
    found = [r for r in ranks]
    return max(found) if found else NONE


def first_reason(reasons: Iterable[str]) -> Optional[str]:
    """The reason reported when there are several: the first in REASONS (an unlisted one after them)."""
    found = sorted(reasons, key=lambda r: (ORDER.get(r, len(REASONS)), r))
    return found[0] if found else None
