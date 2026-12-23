#!/usr/bin/env python3
"""Update the Physical AI booths in Gather from the submission form.

    python refill.py              download the responses, check the links, fill the booths, upload
    python refill.py --dry-run    do everything except the upload, and say what would change
    python refill.py --undo       put the hall back as it was before the last upload
    python refill.py --csv FILE   use a responses file you downloaded yourself

Settings come from .env (copy .env.example): GATHER_API_KEY and RESPONSES_CSV_URL.
Standard library only.
"""
import argparse
import csv
import io
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("This needs Python 3.10 or newer (you have %d.%d)." % sys.version_info[:2])

ROOT = Path(__file__).resolve().parent
SEMESTER = ROOT / "semesters" / "115-1"
COURSE = "PhysicalAI-1"
RETRIES = 3

sys.path.insert(0, str(ROOT))
import gather  # noqa: E402


def course_config():
    cfg = json.loads((SEMESTER / "config.json").read_text(encoding="utf-8"))
    return next(c for c in cfg["courses"] if c["key"] == COURSE)


def save_responses(text, course_en):
    """Keep the header and this course's rows in responses.csv; return the number of rows kept."""
    if text.lstrip().lower().startswith(("<!doctype", "<html")):
        sys.exit("The responses link gave a web page, not a CSV file. The sheet must be shared with "
                 "'anyone with the link', and RESPONSES_CSV_URL must end in /export?format=csv.")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        sys.exit("The responses file is empty.")
    col = next((i for i, h in enumerate(rows[0]) if h.strip().startswith("Course")), None)
    if col is None:
        sys.exit("The responses file has no 'Course' column. Is RESPONSES_CSV_URL the form's response sheet?")
    mine = [r for r in rows[1:] if len(r) > col and course_en.lower() in r[col].lower()]
    with open(SEMESTER / "responses.csv", "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([rows[0], *mine])
    return len(mine)


def run_tool(script, *args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    res = subprocess.run([sys.executable, str(ROOT / "tools" / script), str(SEMESTER), *args],
                         capture_output=True, text=True, encoding="utf-8", env=env)
    if res.returncode:
        print(res.stdout)
        sys.exit(res.stderr.strip() or f"{script} failed")
    return res.stdout


def booths_in_map(game_map, c):
    """(school, group) -> booth number, read from the booth labels ("NTU" over "Group 3") in a map."""
    objs = game_map["objects"]
    slots = json.loads((SEMESTER / "slots" / f"{COURSE}.json").read_text(encoding="utf-8"))["slots"]
    labels = {(o["x"], o["y"]): o["text"]["text"] for o in objs.values()
              if "booth-label" in (o.get("_tags") or []) and o.get("text")}
    dx, dy = c["label_offset"]
    out = {}
    for s in slots:
        tv = objs.get(s["tv"])
        if not tv:
            continue
        school, group = labels.get((tv["x"] + dx, tv["y"] + dy)), labels.get((tv["x"] + dx, tv["y"] + dy + 1), "")
        if school and group.startswith("Group "):
            out[(school, group[len("Group "):])] = s.get("code") or str(s["slot"])
    return out


def read_assignments():
    """(school, group) -> row of assignments.csv, written by the fill."""
    with open(SEMESTER / "assignments.csv", encoding="utf-8-sig", newline="") as f:
        return {(r["school"], r["group"]): r for r in csv.DictReader(f) if r["space"] == COURSE}


def report_changes(before, after_rows):
    after = {k: r["booth"] or r["slot"] for k, r in after_rows.items()}
    new = sorted((k for k in after if k not in before), key=lambda k: int(after[k]))
    moved = sorted((k for k in after if k in before and before[k] != after[k]), key=lambda k: int(after[k]))
    gone = sorted(k for k in before if k not in after)
    for title, keys in (("New groups", new), ("Groups that moved to another booth", moved)):
        if keys:
            print(f"\n{title}:")
            for k in keys:
                r = after_rows[k]
                was = f" (was booth {before[k]})" if k in before else ""
                print(f"  booth {after[k]}{was}: {k[0]} group {k[1]}, {r['title']}")
    if gone:
        print("\nGroups no longer in the hall: " + ", ".join(f"{s} group {g}" for s, g in gone))


def refill(c, args):
    space, map_id = gather.normalize_space_id(c["space"]), c["showcase_map"]
    if args.csv:
        text = Path(args.csv).read_text(encoding="utf-8-sig")
    else:
        url = gather.setting("RESPONSES_CSV_URL")
        with urllib.request.urlopen(url, timeout=60) as r:
            text = r.read().decode("utf-8-sig")
    n = save_responses(text, c["course_en"])
    print(f"{n} {c['course_en']} answers in the form (a group that answered twice counts twice).")

    print("Checking every PDF and YouTube link (a few seconds per group)...")
    out = run_tool("check_links.py", "--csv", str(SEMESTER / "responses.csv"))
    course_word = "  " + c["course_en"].split()[-1] + " "  # check_links starts each line with the course's last word
    broken = ["  " + line[len(course_word):] if line.startswith(course_word) else line
              for line in out.splitlines() if line.startswith("  ")]

    before = None
    for attempt in range(1, RETRIES + 1):
        gather.cmd_pull(space, map_id, force=True)
        work, snap, _ = gather.file_paths(space, map_id)
        if before is None:
            before = booths_in_map(gather.read_json(snap), c)
        fill = run_tool("fill_booths.py", "--csv", str(SEMESTER / "responses.csv"), "--only", COURSE)
        changes = gather.summarize(gather.read_json(snap), gather.read_json(work))
        if not changes or args.dry_run:
            break
        try:
            gather.cmd_push(space, map_id, force=False)
            break
        except SystemExit as e:
            if "changed in Gather since the last pull" not in str(e.code) or attempt == RETRIES:
                raise
            print("Someone changed the hall while this ran (visitors' go-karts do that). Trying again.")

    print("\n" + next(line for line in fill.splitlines() if line.startswith(COURSE)))
    report_changes(before, read_assignments())
    problems = fill.split("problems:\n", 1)[1].splitlines() if "problems:\n" in fill else []
    problems = [p for p in problems if "'wrong file' note" not in p]  # already listed, with the reason, by the link check
    if broken or problems:
        print("\nNeeds a look (see 'When something is wrong' in README.md):")
        for line in broken + problems:
            print(line if line.startswith("  ") else "  " + line.strip())
    if not changes:
        print("\nNothing to change in Gather.")
    elif args.dry_run:
        print("\nDry run: nothing was uploaded. Run without --dry-run to upload.")
    else:
        print("\nDone: the hall in Gather is up to date.")


def undo(c):
    space, map_id = gather.normalize_space_id(c["space"]), c["showcase_map"]
    _, _, backup_dir = gather.file_paths(space, map_id)
    backups = sorted(backup_dir.glob(f"{gather.slug(map_id)}-*.json"))
    if not backups:
        sys.exit("No backup on this computer yet: nothing has been uploaded from here.")
    print(f"Putting back {backups[-1].name} (the hall as it was before the last upload).")
    gather.cmd_pull(space, map_id, force=True)
    work, _, _ = gather.file_paths(space, map_id)
    gather.write_json(work, gather.read_json(backups[-1]))
    gather.cmd_push(space, map_id, force=True)
    print("Done. The next normal run fills the booths from the form again, so fix the cause first.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="do everything except the upload")
    p.add_argument("--undo", action="store_true", help="put back the hall as it was before the last upload")
    p.add_argument("--csv", help="a responses CSV file to use instead of downloading the sheet")
    args = p.parse_args()
    gather.load_env()
    c = course_config()
    if args.undo:
        undo(c)
    else:
        refill(c, args)


if __name__ == "__main__":
    main()
