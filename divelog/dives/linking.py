"""Group header pages into dives and link every other page to the dive it belongs to."""

from .. import natural_key
from .dates import valid_date
from .header import Dive, is_header, merge_continuation, parse_header
from .patterns import PHOTO_NAME_NO, PHOTO_STAMP


RELINK_MAX_PAGES = 6  # a photo page may be re-linked to a dive whose header is this close


def find_headers(by_file: dict):
    """Parse every header page; a repeated header with the same dive number is merged into its dive.

    Returns (dives, header_dive) where header_dive maps (file, page) -> index into dives.
    """
    dives: list[Dive] = []
    header_dive = {}
    for f in sorted(by_file, key=natural_key):
        prev = None
        for p, printed, t in by_file[f]:
            if not (printed and is_header(t)):
                continue
            d = parse_header(t, f, p)
            if (prev is not None and d.dive_no is not None and d.dive_no == dives[prev].dive_no
                    and merge_continuation(dives[prev], d)):
                header_dive[(f, p)] = prev
                dives[prev].pages.append(p)
                dives[prev].cont_pages.add(p)
                continue
            d.pages.append(p)
            dives.append(d)
            prev = len(dives) - 1
            header_dive[(f, p)] = prev
    return dives, header_dive


def link_pages(by_file: dict, dives: list[Dive], by_file_idx: dict, header_dive: dict) -> list:
    """Link every page to the most recent header above it (or a nearby dive its photo names point at).

    Returns [file, page, dive index or None, link_method, link_check] rows; also fills each
    dive's pages and photo_dates.
    """
    links = []
    for f in sorted(by_file, key=natural_key):
        idxs = by_file_idx.get(f, [])
        current = None
        for p, printed, t in by_file[f]:
            if (f, p) in header_dive:
                current = header_dive[(f, p)]
                is_cont = p in dives[current].cont_pages
                links.append([f, p, current, "header-cont" if is_cont else "header", ""])
                continue
            if current is None:
                links.append([f, p, None, "none", ""])
                continue
            target, method, check = current, "sequence", ""
            if printed:
                nums = {int(n) for n in PHOTO_NAME_NO.findall(t)}
                if nums:
                    if dives[current].dive_no in nums:
                        check = "photo-name-ok"
                    else:
                        near = [i for i in idxs if dives[i].dive_no in nums
                                and abs(dives[i].header_page - p) <= RELINK_MAX_PAGES]
                        if near:
                            target = min(near, key=lambda i: abs(dives[i].header_page - p))
                            method, check = "photo-name", "photo-name-ok"
                        elif dives[current].dive_no is not None and \
                                any(0 < abs(n - dives[current].dive_no) <= 5 for n in nums):
                            check = "photo-name-conflict"
            dives[target].pages.append(p)
            if printed:
                for y, mo, da in PHOTO_STAMP.findall(t):
                    if dt := valid_date(int(da), int(mo), int(y), 1990, 2030):
                        dives[target].photo_dates.append(dt)
            links.append([f, p, target, method, check])
    return links
