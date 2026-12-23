#!/usr/bin/env python3
"""Fill course booths from the submission form's response CSV.

    python tools/fill_booths.py semesters/115-1 [--csv semesters/115-1/responses.csv] [--only DataMining-1 ...]

Reads <semester>/config.json and <semester>/slots/*.json, edits the local working copies of
each showcase map (maps/<space>/<mapId>.json; pull them first), and writes
<semester>/assignments.csv. Review with `gather.py status` or tools/render_map.py, then push.

Rules:
  - one booth per (course, school, group), since schools number their groups separately; if a
    group submitted more than once, the latest answer (by the form's timestamp) wins;
  - a course's groups go to the space whose config "groups" range contains the number;
  - a space with "overflow_of": KEY takes the groups that do not fit in space KEY's booths, in the
    same order, from its booth 1 on (Generative AI: GenAI-2 only fills once GenAI-1 is full);
  - with "order": "group" (the halls from tools/build_hall.py), a space's groups fill its booths
    in order of group number, and groups with the same number (from different schools) in order
    of school abbreviation, with no gaps; "order": "school" sorts by school first; "order":
    "school-rooms" keeps each school's booths together in one hall and, where it fits, in one room
    (see school_rooms(); the Generative AI TA's request of 22 Dec 2026). Otherwise group
    n fills slot n - first + 1 (gaps leave empty booths), and two schools' groups with the same
    number would share a booth: the second is left out and reported;
  - TV: the YouTube video (type 3); board: the PDF (type 1), as tools/check_links.py worked them
    out in <semester>/links.csv (run that first: it turns folders into the PDF inside and checks
    that each link opens publicly). Every group gets its booth. A link that was given but cannot be
    shown (not public, a zip, a Dropbox folder, a private video ...) turns that TV or board into a
    note saying the group uploaded the wrong file to the submission form; a link left empty leaves
    the TV or board as plain furniture;
  - a "SCHOOL Group n" label at the course's label_offset from the TV, in the course's
    label_color (default white) and label_size (default 120); with "label_lines": 2 the school and
    "Group n" go on two lines, each centred across label_width tiles (4: a stage booth's mat);
  - an object tagged "hall-directory" (the hall's information desk) gets the booth directory as its
    note text: the hall's rooms row by row with their booth numbers (tools/hall_map.py), then every
    group of the course by school, with booth number, room and title; groups in the course's other
    hall (Generative AI) are listed with that hall's "hall_name" and "campus_door" from config.json;
  - if the group gave an interactive-project link, a desktop computer at the course's link_offset
    from the TV, as a note object (type 6): Gather shows the note text with the URL as a link that
    opens in a new tab, so sites that refuse to be embedded still work.
Running it again rebuilds every booth from the CSV.
"""
import argparse
import csv
import json
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TV_HIGHLIGHT = "https://cdn.gather.town/storage.googleapis.com/gather-town.appspot.com/internal-dashboard/images/jM6aCsLaiHdqi0jQGCKQm"
LABEL_TAG = "booth-label"
LINK_TAG = "booth-link"
QUESTION_KEYS = {  # column -> text (or texts, as the form was edited) that starts the form question title
    "course": "Course", "school": "School", "group": "Group number", "title": "Project title",
    "members": "Group members", "video": "YouTube link", "pdf": ("Google Drive or Dropbox link", "Google Drive link to your PDF"),
    "link": "Interactive project link",
}
OPTIONAL_KEYS = {"link"}  # columns that older response sheets may lack
# "Graphic design desktop" from Gather's object catalog, front view (copied from the campus map).
DESKTOP = {
    "_name": "Graphic design desktop", "templateId": "Qdgnw4ZyTgiJt90HfN--", "color": "#ECE9F0",
    "normal": "https://cdn.gather.town/storage.googleapis.com/gather-town.appspot.com/internal-dashboard/images/-RoLgekAOUAuFwOcl3MpD",
    "width": 2, "height": 2, "offsetX": 8, "offsetY": 8, "orientation": 0,
}


def slug(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")


def youtube_id(url):
    m = re.search(r"(?:youtu\.be/|v=|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


def pdf_embed(url):
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/file/d/{m.group(1)}/preview"
    m = re.search(r"docs\.google\.com/(presentation|document)/d/([A-Za-z0-9_-]+)", url)
    if m and "rtpof=true" in url:  # an Office file kept in Drive: only the Drive file preview shows it
        return f"https://drive.google.com/file/d/{m.group(2)}/preview"
    if m:
        return f"https://docs.google.com/{m.group(1)}/d/{m.group(2)}/preview"
    return url.strip()


CHAR_WIDTH = 0.144  # px of map per character per unit of TextV2 size (DM Sans, measured in Gather: size 120 ~ 17 px)
WRONG_FILE = "{who} uploaded the wrong file to the submission form :("


def read_links(semester_dir):
    """(course, school, group) -> row of tools/check_links.py's links.csv."""
    path = semester_dir / "links.csv"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {(r["course"], r["school"], int(r["group"])): r for r in csv.DictReader(f)}


def link_status(row, r, field):
    """(URL to show, ok) for "pdf" or "video": ok is True, False (given but cannot be shown) or None (not given)."""
    given = r[field]
    if not given:
        return "", None
    if not row or row[field] != given:
        return None, None  # not checked: the caller falls back and reports it
    if row[f"{field}_override"].strip():
        return row[f"{field}_override"].strip(), True
    if row[f"{field}_ok"] == "yes":
        return row["pdf_embed" if field == "pdf" else "video_url"], True
    return "", False


def school_abbr(choice):
    m = re.search(r"\(([^)]+)\)\s*$", choice)
    return m.group(1) if m else choice.split()[0]


def new_key(objs):
    key = "L" + uuid.uuid4().hex[:3]
    while key in objs:
        key = "L" + uuid.uuid4().hex[:3]
    return key


def reuse_or_new(objs, reuse, tag, x, y, id_prefix):
    """Key and id for a label or computer at (x, y): the removed one's if it stood there, else new ones."""
    key, oid = reuse.pop((tag, x, y), (None, None))
    if key is None or key in objs:
        key, oid = new_key(objs), f"{id_prefix}_{uuid.uuid4()}"
    return key, oid


def read_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        cols = {}
        for key, start in QUESTION_KEYS.items():
            matches = [i for i, h in enumerate(header) if h.strip().startswith(start)]  # start: str or tuple
            if matches:
                cols[key] = matches[0]
            elif key not in OPTIONAL_KEYS:
                sys.exit(f"{path}: no column starting with {start!r}; columns are {header}")
        rows = [{"row": n, "time": row[0].strip(),  # n: the sheet's row number (header is row 1)
                 **{k: (row[cols[k]].strip() if k in cols and cols[k] < len(row) else "") for k in QUESTION_KEYS}}
                for n, row in enumerate(reader, start=2) if any(c.strip() for c in row)]
    # Sort by the form's timestamp (first column) so that "last row wins" means the latest answer:
    # a sheet can be re-sorted by hand. The sheet's locale decides day/month order; use the order
    # that reads every row, and keep the sheet order if neither (or both) does.
    readings = []
    for fmt in ("%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            readings.append([datetime.strptime(r["time"], fmt) for r in rows])
        except ValueError:
            pass
    if len(readings) != 1:
        return rows
    return [r for _, r in sorted(zip(readings[0], rows), key=lambda t: t[0])]


def school_name(choice):
    """English name of a form school choice like '國立清華大學 National Tsing Hua University (NTHU)'."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", choice).strip()
    words = name.split(" ", 1)
    return words[1] if len(words) == 2 and not words[0].isascii() else name


def write_directory(semester_dir, cfg, c, m, entries):
    """Put the booth directory in the note of the map's "hall-directory" object (the info desk).

    entries: (space key, slot dict, group, school choice, title) for every group of the course, in
    this hall or in another hall of the same course (Generative AI has two)."""
    desks = [o for o in m["objects"].values() if "hall-directory" in (o.get("_tags") or [])]
    if not desks:
        return
    from hall_map import load_layout, room_rows
    title = c.get("directory_title", c["course_en"])
    halls = {x["key"]: x for x in cfg["courses"] if x["course_en"] == c["course_en"]}
    elsewhere = sorted({e[0] for e in entries if e[0] != c["key"]})
    lines = [f"{title}: booth directory", "",
             "Find your school below, then the group number. The booth number is written on the booth's stage"
             + (", and the hall map on the desk across the entrance shows where each number is."
                if c.get("hall_map_drive_id") else ".")]
    for k in elsewhere:
        name, door = halls[k].get("hall_name", k), halls[k].get("campus_door", "that hall's door")
        lines.append(f'Groups marked "{name}" are not in this hall: go back to the TAICA campus and take {door}.')
    layout = load_layout(semester_dir, c["key"])
    if layout:
        lines += ["", "Rooms in this hall, top to bottom and left to right (booth numbers in brackets):",
                  *room_rows(layout)]
    lines += ["", "Groups by school:"]
    by_school = {}
    for e in entries:
        by_school.setdefault(school_abbr(e[3]), []).append(e)
    for abbr in sorted(by_school, key=str.upper):
        es = sorted(by_school[abbr], key=lambda e: e[2])
        lines += ["", f"{abbr}, {school_name(es[0][3])}"]
        for space, slot, group, _, title_ in es:
            where = f"booth {slot.get('code') or slot['slot']}"
            if slot.get("building"):
                where += f", {slot['building']}"
            if space != c["key"]:
                where = f"{halls[space].get('hall_name', space)}, {where}"
            lines.append(f"Group {group}: {where}. {title_}")
    for o in desks:
        o.update(type=6, properties={"message": "\n".join(lines)})


def place_schools(order, size, cap, budget=200_000):
    """Rooms for each school in `order` (largest first), {school: [(room index, count)]}, or None.

    A school goes into the first room with space for all its groups, else into a run of empty rooms in
    booth order. When that leaves a later school without a place, the earlier schools try their next
    choices (depth-first, so when first-fit works its answer is the one returned). A hall filled exactly
    needs this: with four rooms of 21 and schools of 20, 20, 13, 10, 7, 3, 3, 2, 2, 2, 1, 1, first-fit
    strands one school of 2. Gives up (None) after `budget` steps."""
    used = [0] * len(cap)
    blocks = {}
    steps = 0

    def options(need):
        for r in range(len(cap)):
            if cap[r] - used[r] >= need:
                yield [(r, need)]
        for start in range(len(cap)):  # a run of empty rooms
            run, total = [], 0
            for r in range(start, len(cap)):
                if used[r]:
                    break
                run.append(r)
                total += cap[r]
                if total >= need:
                    break
            if total >= need and len(run) > 1:
                out, left = [], need
                for r in run:
                    out.append((r, min(left, cap[r])))
                    left -= out[-1][1]
                yield out

    def place(i):
        nonlocal steps
        if i == len(order):
            return True
        n = order[i]
        for opt in list(options(size[n])):
            steps += 1
            if steps > budget:
                return False
            for r, cnt in opt:
                used[r] += cnt
            blocks[n] = opt
            if place(i + 1):
                return True
            for r, cnt in opt:
                used[r] -= cnt
            del blocks[n]
        return False

    return blocks if place(0) else None


def school_rooms(semester_dir, key, nxt, groups, problems):
    """Booths for "order": "school-rooms": each school's groups kept together, a school never split
    between the two halls, and as far as possible not split between rooms.

    The schools are first shared between the hall and its overflow hall (if any): the most schools that
    fit go to the first hall, then the fullest first hall, taking the first such sharing whose schools
    can also be packed into rooms without splitting one. Inside a hall, schools are placed largest first into the first room
    ("building" in the slots file) with space; a school bigger than every room's free space takes a run
    of empty rooms in booth order; place_schools() revises earlier choices when that strands a school.
    Within a room, schools follow in order of abbreviation and groups in
    order of number. Returns {group key: (hall, slot index)}, or None to fall back to plain school order."""
    from itertools import combinations
    halls = [key] + ([nxt] if nxt else [])
    slots = {h: json.loads((semester_dir / "slots" / f"{h}.json").read_text(encoding="utf-8"))["slots"] for h in halls}
    by_school = {}
    for k in groups:
        by_school.setdefault(school_abbr(k[1]).upper(), []).append(k)
    names = sorted(by_school)
    size = {n: len(by_school[n]) for n in names}
    rooms_of = {}
    for hall in halls:
        rooms = []  # [building, [slot indices]]
        for i, sl in enumerate(slots[hall]):
            if rooms and rooms[-1][0] == sl.get("building", ""):
                rooms[-1][1].append(i)
            else:
                rooms.append([sl.get("building", ""), [i]])
        rooms_of[hall] = rooms

    def pack(share, budget):
        """{hall: {school: [(room index, count)]}} for this sharing of schools, or None."""
        out = {}
        for hall in halls:
            order = sorted(share[hall], key=lambda n: (-size[n], n))
            out[hall] = place_schools(order, size, [len(r[1]) for r in rooms_of[hall]], budget)
            if out[hall] is None:
                return None
        return out

    if not nxt:
        packed = pack({key: names}, 200_000)
        if packed is None:
            problems.append(f"{key}: the schools do not fit in its rooms without splitting one; plain school order used")
            return None
    else:
        if len(names) > 20:
            problems.append(f"{key}: too many schools to share between halls; plain school order used")
            return None
        # most schools in the first hall, then the fullest first hall; the first sharing that also packs
        # into rooms wins (with four rooms of 21 filled exactly, the fullest sharing may not pack)
        candidates = []
        for r in range(len(names), -1, -1):
            for first in combinations(names, r):
                n1 = sum(size[n] for n in first)
                if n1 <= len(slots[key]) and sum(size.values()) - n1 <= len(slots[nxt]):
                    candidates.append((-r, -n1, first))
        candidates.sort(key=lambda c: c[:2])  # stable: equal candidates stay in combinations() order
        packed = None
        for _, _, first in candidates[:2000]:
            packed = pack({key: list(first), nxt: [n for n in names if n not in first]}, 20_000)
            if packed:
                break
        if not packed:
            problems.append(f"{key}: the schools cannot be shared between {key} and {nxt} and packed into rooms "
                            "without splitting one; plain school order used")
            return None
    out = {}
    for hall in halls:
        rooms, blocks = rooms_of[hall], packed[hall]
        for r in range(len(rooms)):
            here = [n for n in blocks if any(rr == r for rr, _ in blocks[n])]
            # a school running on from the previous room comes first, the others by abbreviation
            here.sort(key=lambda n: (blocks[n][0][0] == r, n))
            pos = 0
            for n in here:
                before = sum(cnt for rr, cnt in blocks[n] if rr < r)
                cnt = next(cnt for rr, cnt in blocks[n] if rr == r)
                for j, k in enumerate(by_school[n][before:before + cnt]):
                    out[k] = (hall, rooms[r][1][pos + j])
                pos += cnt
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("semester_dir", type=Path)
    p.add_argument("--csv", type=Path)
    p.add_argument("--only", nargs="+", metavar="KEY", help="fill only these spaces (config keys); leave the others alone")
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = json.loads((a.semester_dir / "config.json").read_text(encoding="utf-8"))
    csv_path = a.csv or ROOT / cfg["form"]["responses_csv"]
    links = read_links(a.semester_dir)

    latest, problems = {}, []
    for r in read_rows(csv_path):
        if not r["group"].isdigit():
            problems.append(f"row {r['row']}: group number {r['group']!r} is not a number")
            continue
        # schools number their groups separately, so a group is (course, school, number)
        latest[(r["course"], r["school"], int(r["group"]))] = (r["row"], r)

    spaces = {}
    for c in cfg["courses"]:
        if a.only and c["key"] not in a.only:
            continue
        map_file = ROOT / "maps" / slug(c["space"].replace("/", "\\")) / f"{slug(c['showcase_map'])}.json"
        if not map_file.exists():
            sys.exit(f"{map_file} missing; pull it first: python gather.py pull {c['showcase_map']} --space \"{c['space']}\"")
        m = json.loads(map_file.read_text(encoding="utf-8"))
        slot_file = json.loads((a.semester_dir / "slots" / f"{c['key']}.json").read_text(encoding="utf-8"))
        if slot_file.get("map") and slot_file["map"] != slug(c["showcase_map"]):
            sys.exit(f"slots/{c['key']}.json was built for map {slot_file['map']}, but config.json's showcase_map "
                     f"is {c['showcase_map']}; point showcase_map at the map the hall was written to")
        slots = slot_file["slots"]
        objs = m["objects"]
        for s in slots:  # reset every booth to empty furniture
            for k in (s["tv"], s["board"]):
                if k and k in objs:
                    objs[k].update(type=0, properties={}, previewMessage="")
                    objs[k].pop("highlighted", None)
        reuse = {}  # (tag, x, y) -> (key, id) of the labels and computers removed here, reused so a rerun changes nothing
        for k in [k for k, o in objs.items() if {LABEL_TAG, LINK_TAG} & set(o.get("_tags") or [])]:
            o = objs.pop(k)
            reuse[(LABEL_TAG if LABEL_TAG in o["_tags"] else LINK_TAG, o["x"], o["y"])] = (k, o.get("id"))
        spaces[c["key"]] = (c, map_file, m, slots, reuse)

    def space_for(course, group):
        for c in cfg["courses"]:
            if c.get("overflow_of"):
                continue
            lo, hi = c["groups"]
            if c["course_en"].lower() in course.lower() and group >= lo and (hi is None or group <= hi):
                return c["key"]

    targets = {key: space_for(key[0], key[2]) for key in latest}
    # a space with "overflow_of": KEY takes, in order, the groups that do not fit in space KEY's booths
    overflow = {c["overflow_of"]: c["key"] for c in cfg["courses"] if c.get("overflow_of")}
    order = {}  # (space, (course, school, group)) -> slot index, for spaces that order booths
    for c in cfg["courses"]:
        sort_key = {"group": lambda k: (k[2], school_abbr(k[1]).upper()),
                    "school": lambda k: (school_abbr(k[1]).upper(), k[2]),
                    "school-rooms": lambda k: (school_abbr(k[1]).upper(), k[2])}.get(c.get("order"))
        if not sort_key or c.get("overflow_of"):
            continue
        mine = sorted((k for k, t in targets.items() if t == c["key"]), key=sort_key)
        nxt = overflow.get(c["key"])
        if c.get("order") == "school-rooms":
            placed = school_rooms(a.semester_dir, c["key"], nxt, mine, problems)
            if placed is not None:
                for k, (hall, idx) in placed.items():
                    targets[k] = hall
                    order[(hall, k)] = idx
                continue
        full = (len(json.loads((a.semester_dir / "slots" / f"{c['key']}.json").read_text(encoding="utf-8"))["slots"])
                if nxt else len(mine))
        for i, k in enumerate(mine):
            if i < full:
                order[(c["key"], k)] = i
            else:
                targets[k] = nxt
                order[(nxt, k)] = i - full

    all_slots = {c["key"]: json.loads((a.semester_dir / "slots" / f"{c['key']}.json").read_text(encoding="utf-8"))["slots"]
                 for c in cfg["courses"] if (a.semester_dir / "slots" / f"{c['key']}.json").exists()}
    directory = []  # (space, slot, group, school choice, title) of every group that has a booth, for the info desks
    assignments, taken = [], {}  # taken: (space, slot index) -> (row, school) that filled it
    jobs = []  # (group key, latest answer, space)
    for key, val in sorted(latest.items(), key=lambda kv: (kv[0][0], kv[0][2], kv[0][1])):
        if not targets[key]:
            problems.append(f"row {val[0]}: no space for course {key[0]!r} group {key[2]}")
            continue
        jobs.append((key, val, targets[key]))
    for (course, school, group), (row_no, r), target in jobs:
        if target not in spaces:  # left out with --only, but still listed in the other hall's directory
            tc = next(x for x in cfg["courses"] if x["key"] == target)
            idx = order.get((target, (course, school, group)), group - tc["groups"][0])
            if target in all_slots and idx < len(all_slots[target]):
                directory.append((target, all_slots[target][idx], group, school, r["title"]))
            continue
        c, _, m, slots, reuse = spaces[target]
        idx = order.get((target, (course, school, group)), group - c["groups"][0])
        if idx >= len(slots):
            problems.append(f"row {row_no}: {target} has {len(slots)} booths, group {group} does not fit")
            continue
        if (target, idx) in taken:
            other_row, other_school = taken[(target, idx)]
            problems.append(f"row {row_no}: {target} group {group} ({school}) left out: booth {idx + 1} "
                            f"already holds group {group} of {other_school} (row {other_row})")
            continue
        taken[(target, idx)] = (row_no, school)
        s, objs = slots[idx], m["objects"]
        directory.append((target, s, group, school, r["title"]))
        abbr = school_abbr(r["school"])
        who = f"Group {group} ({abbr})"
        row = links.get((course, school, group))
        video_url, video_ok = link_status(row, r, "video")
        if video_url is None:
            vid = youtube_id(r["video"])
            video_url, video_ok = (f"https://youtu.be/{vid}", True) if vid else ("", False)
            problems.append(f"row {row_no}: {target} group {group}: video link not checked; run tools/check_links.py")
        pdf_url, pdf_ok = link_status(row, r, "pdf")
        if pdf_url is None:
            pdf_url, pdf_ok = pdf_embed(r["pdf"]), True
            problems.append(f"row {row_no}: {target} group {group}: PDF link not checked; run tools/check_links.py")
        tv = objs[s["tv"]]
        if video_ok:
            tv.update(type=3, properties={"video": video_url}, highlighted=TV_HIGHLIGHT,
                      previewMessage=f"{who}: {r['title']}. Press X to watch the video")
        elif video_ok is False:
            tv.update(type=6, properties={"message": WRONG_FILE.format(who=who)}, highlighted=TV_HIGHLIGHT,
                      previewMessage=f"{who}: press X")
            problems.append(f"row {row_no}: {target} group {group}: video cannot be shown; 'wrong file' note")
        if not s["board"]:
            problems.append(f"row {row_no}: {target} slot {s['slot']} has no PDF board; the PDF is not shown")
        elif pdf_ok:
            objs[s["board"]].update(type=1, properties={"url": pdf_url},
                                    previewMessage=f"Group {group}: press X to read the abstract or slides (PDF)")
        elif pdf_ok is False:
            objs[s["board"]].update(type=6, properties={"message": WRONG_FILE.format(who=who)},
                                    previewMessage=f"{who}: press X")
            problems.append(f"row {row_no}: {target} group {group}: PDF cannot be shown; 'wrong file' note")
        dx, dy = c["label_offset"]
        size = c.get("label_size", 120)
        if c.get("label_lines") == 2:
            # school on one line, "Group n" under it, each centred across label_width tiles (the booth's mat)
            box = c.get("label_width", 4) * 32
            lines = [(abbr, 0, 4), (f"Group {group}", 1, -2)]
        else:
            box, lines = None, [(f"{abbr} Group {group}", 0, 15.5)]
        for words, line_dy, off_y in lines:
            off_x = max(0.0, (box - len(words) * size * CHAR_WIDTH) / 2) if box else 22.25
            key, oid = reuse_or_new(objs, reuse, LABEL_TAG, tv["x"] + dx, tv["y"] + dy + line_dy, "Text V2")
            objs[key] = {
                "_name": "TextV2", "_tags": [LABEL_TAG], "templateId": "Text V2", "id": oid,
                "type": 0, "x": tv["x"] + dx, "y": tv["y"] + dy + line_dy, "width": 2, "height": 2,
                "offsetX": round(off_x, 2), "offsetY": off_y,
                "orientation": 0, "color": "default", "normal": "/images/text-tool-thumbnail.png", "properties": {},
                "zIndex": (tv.get("zIndex") or 0) + 2,
                "text": {"text": words, "font": "dmsans", "size": size, "color": c.get("label_color", "#FFFFFF")},
            }
            if not objs[key]["offsetX"]:
                del objs[key]["offsetX"]  # Gather drops a zero offset; leaving it out keeps reruns from changing the map
        link = r["link"]
        if link and not re.match(r"https?://\S+$", link):
            problems.append(f"row {row_no}: {target} group {group}: interactive link {link!r} is not a web address; left out")
            link = ""
        if link:
            lx, ly = c.get("link_offset", [4, 0])
            cx, cy = s.get("link") or [tv["x"] + lx, tv["y"] + ly]  # a slot's own "link" [x, y] overrides the offset
            key, oid = reuse_or_new(objs, reuse, LINK_TAG, cx, cy, DESKTOP["templateId"])
            objs[key] = {
                **DESKTOP, "_tags": [LINK_TAG], "id": oid,
                "x": cx, "y": cy, "zIndex": (tv.get("zIndex") or 0) + 1,
                "type": 6, "properties": {"message": f"Group {group} ({abbr}): {r['title']}\n\nTry the project (opens in a new tab):\n{link}"},
                "previewMessage": f"Group {group}: press X for the link to try the project",
            }
        assignments.append([target, group, abbr, r["title"], s["slot"], s.get("code", ""), s.get("building", ""),
                            tv["x"], tv["y"],
                            video_url if video_ok else ("wrong file" if video_ok is False else ""),
                            pdf_url if pdf_ok else ("wrong file" if pdf_ok is False else ""), link])

    for c, map_file, m, *_ in spaces.values():
        write_directory(a.semester_dir, cfg, c, m,
                        [d for d in directory if next(x for x in cfg["courses"] if x["key"] == d[0])["course_en"] == c["course_en"]])
        map_file.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    out = a.semester_dir / "assignments.csv"
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["space", "group", "school", "title", "slot", "booth", "building", "x", "y", "video", "pdf", "link"])
        w.writerows(assignments)
    for key, (c, _, _, slots, _) in spaces.items():
        used = sum(1 for x in assignments if x[0] == key)
        n_links = sum(1 for x in assignments if x[0] == key and x[11])
        print(f"{key}: {used} of {len(slots)} booths filled, {n_links} with an interactive link")
    print(f"wrote {out}")
    if problems:
        print("problems:\n  " + "\n  ".join(problems))


if __name__ == "__main__":
    main()
