"""Repair dive numbers that OCR misread, using the neighbouring dives in the same file.

Each repair walks the dives of one file in page order and edits them in place, so later dives in the
same pass see the earlier repairs.
"""

from .header import Dive


def _no_at(dives: list[Dive], idxs: list[int], k: int):
    """Dive number of the k-th dive in a file, or None if there is no such dive or it is unreadable."""
    return dives[idxs[k]].dive_no if 0 <= k < len(idxs) else None


def neighbour_nos(dives, idxs, k) -> list[int]:
    return [n for n in (_no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1)) if n is not None]


def repair_slips(dives, idxs) -> None:
    """A wild number between neighbours n-1 and n+1 becomes n."""
    for k in range(1, len(idxs) - 1):
        d, a, b = dives[idxs[k]].dive_no, _no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1)
        if None in (d, a, b) or abs(a - b) != 2:
            continue
        mid = (a + b) // 2
        if abs(d - mid) > 3 and abs(d - a) > 3 and abs(d - b) > 3:
            dives[idxs[k]].dive_no = mid
            dives[idxs[k]].reasons.append("dive-no-repaired")


def repair_lost_digit(dives, idxs) -> None:
    """A number that lost a digit to a stray glyph ("68¢" for 681): try adding one digit."""
    for k, i in enumerate(idxs):
        d = dives[i]
        if d.dive_no is None:
            continue
        nbs = neighbour_nos(dives, idxs, k)
        if not nbs or any(abs(d.dive_no - n) <= 3 for n in nbs):
            continue
        cands = {int(f"{d.dive_no}{x}") for x in range(10)} | {int(f"{x}{d.dive_no}") for x in range(1, 10)}
        good = [c for c in cands if any(abs(c - n) <= 3 for n in nbs)]
        a, b = _no_at(dives, idxs, k - 2), _no_at(dives, idxs, k - 1)
        if k >= 2 and None not in (a, b) and abs(a - b) == 1 and (b + (b - a)) in cands:
            good = [b + (b - a)]  # a run stepping by exactly 1 predicts the next number
        if len(good) == 1:
            d.dive_no = good[0]
            d.reasons.append("dive-no-repaired")


def infer_missing(dives, idxs) -> None:
    """An unreadable number inside a +/-1 run, or in a gap of 2, is inferred from its neighbours."""
    for k, i in enumerate(idxs):
        d = dives[i]
        if d.dive_no is not None:
            continue
        prv, nxt, prv2 = _no_at(dives, idxs, k - 1), _no_at(dives, idxs, k + 1), _no_at(dives, idxs, k - 2)
        guess = None
        if prv is not None and nxt is not None and abs(prv - nxt) == 2:
            guess = (prv + nxt) // 2
        elif prv is not None and prv2 is not None and abs(prv - prv2) == 1:
            guess = prv + (prv - prv2)
            if nxt is not None and abs(nxt - guess) > 1:
                guess = None
        if guess is not None and guess > 0:
            d.dive_no = guess
            d.reasons.append("dive-no-inferred")


DIVE_NO_REPAIRS = [repair_slips, repair_lost_digit, infer_missing]
