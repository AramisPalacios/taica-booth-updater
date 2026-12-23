#!/usr/bin/env python3
"""Check every group's PDF and YouTube links and work out what each booth can show.

    python tools/check_links.py semesters/115-1 [--csv responses.csv]

Writes <semester>/links.csv, which tools/fill_booths.py reads: one row per (course, school,
group), the latest submission winning, as in fill_booths.py. Links are opened without signing in,
the way a visitor's browser would.

PDF (the whiteboard):
  - Drive file: must open publicly; embeds https://drive.google.com/file/d/<id>/preview, which
    shows PDF, PowerPoint, Word and images. A zip or other file type cannot be shown.
  - Drive folder: listed through drive.google.com/embeddedfolderview; the board shows the PDF in it
    (a name with "slides" or 簡報 wins when there are several), else a PowerPoint or Word file.
  - Google Slides or Docs: /preview must open publicly; links with rtpof=true are Office files kept
    in Drive and use the Drive file preview.
  - Dropbox file: ?raw=1. A Dropbox folder cannot be listed or embedded.
Video (the TV): the YouTube id must be readable and YouTube's oEmbed endpoint must answer 200
(it answers 401 for private videos and videos that refuse embedding, 404 for missing ones).

pdf_ok / video_ok: "yes", "no" (a link was given but cannot be shown: fill_booths.py then puts a
"wrong file" note on that board or TV) or "" (nothing was given). Fill pdf_override or
video_override with a URL chosen by hand (a link a group sent by email, say); a rerun keeps it
while the group's submitted link is unchanged, and an override always counts as showable.
"""
import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fill_booths import ROOT, read_rows, youtube_id  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (booth link checker)", "Accept-Language": "en"}
SLIDE_WORDS = re.compile(r"slide|簡報|presentation|ppt|deck", re.I)
PREVIEWABLE = re.compile(r"\.(pdf|pptx?|docx?|xlsx?|png|jpe?g|gif)$", re.I)
COLUMNS = ["course", "school", "group", "pdf", "pdf_kind", "pdf_file", "pdf_embed", "pdf_ok", "pdf_problem",
           "pdf_override", "video", "video_url", "video_ok", "video_problem", "video_override"]


def fetch(url):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.geturl(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, url, str(e)


def page_title(text):
    m = re.search(r"<title>([^<]*)</title>", text)
    return re.sub(r"\s+-\s+Google[^-]*$", "", html.unescape(m.group(1))).strip() if m else ""


def public(status, final_url):
    return status == 200 and "accounts.google.com" not in final_url


def drive_file(fid):
    """(file name, embed URL, ok, problem)"""
    status, final, text = fetch(f"https://drive.google.com/file/d/{fid}/view")
    embed = f"https://drive.google.com/file/d/{fid}/preview"
    if not public(status, final):
        return "", embed, False, f"Drive file is not shared publicly (HTTP {status})"
    name = page_title(text)
    if "." in name[-6:] and not PREVIEWABLE.search(name):
        return name, embed, False, f"the file is {name!r}, which Drive cannot preview"
    return name, embed, True, ""


def drive_folder(fid):
    status, final, text = fetch(f"https://drive.google.com/embeddedfolderview?id={fid}")
    if not public(status, final):
        return "", "", False, f"Drive folder is not shared publicly (HTTP {status})"
    files = re.findall(r'href="https://drive\.google\.com/file/d/([A-Za-z0-9_-]+)/view[^"]*".*?'
                       r'flip-entry-title">([^<]*)<', text, re.S)
    files = [(i, html.unescape(n)) for i, n in files]
    names = ", ".join(n for _, n in files) or "nothing"
    for ext in (r"\.pdf$", r"\.pptx?$", r"\.docx?$"):
        found = [f for f in files if re.search(ext, f[1], re.I)]
        if found:
            break
    else:
        return "", "", False, f"the folder holds no PDF, slides or document ({names})"
    pick = next((f for f in found if SLIDE_WORDS.search(f[1])), found[0])
    note = f"folder: picked {pick[1]!r} of {names}" if len(files) > 1 else ""
    return pick[1], f"https://drive.google.com/file/d/{pick[0]}/preview", True, note


def google_doc(kind, did, url):
    if "rtpof=true" in url:  # an Office file stored in Drive, opened in the Slides/Docs editor
        return drive_file(did)
    embed = f"https://docs.google.com/{kind}/d/{did}/preview"
    status, final, text = fetch(embed)
    if not public(status, final):
        return "", embed, False, f"Google {kind} is not shared publicly (HTTP {status})"
    return page_title(text), embed, True, ""


def check_pdf(url):
    """(kind, file name, embed URL, ok, problem); ok is None when nothing was given."""
    if not url:
        return "none", "", "", None, ""
    if m := re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([A-Za-z0-9_-]+)", url):
        return ("drive-file", *drive_file(m.group(1)))
    if m := re.search(r"drive\.google\.com/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]+)", url):
        return ("drive-folder", *drive_folder(m.group(1)))
    if m := re.search(r"docs\.google\.com/(presentation|document|spreadsheets)/d/([A-Za-z0-9_-]+)", url):
        return (m.group(1), *google_doc(m.group(1), m.group(2), url))
    if "dropbox.com/scl/fo/" in url or "dropbox.com/sh/" in url:
        name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1])
        what = f"{name!r} in a Dropbox folder" if "." in name[-6:] else "a Dropbox folder"
        return "dropbox-folder", name, "", False, f"{what} cannot be shown on a board"
    if "dropbox.com" in url:
        raw = re.sub(r"([?&])dl=[01]", r"\1raw=1", url) if "dl=" in url else url + ("&" if "?" in url else "?") + "raw=1"
        return "dropbox-file", "", raw, True, ""
    if re.match(r"https?://\S+$", url):
        return "other", "", url, True, "not a Drive, Google or Dropbox link: check that it shows on the board"
    return "other", "", "", False, f"{url!r} is not a web address"


def check_video(url):
    """(video URL, ok, problem); ok is None when nothing was given."""
    if not url:
        return "", None, ""
    vid = youtube_id(url)
    if not vid:
        return "", False, "no YouTube video id in the link"
    watch = f"https://youtu.be/{vid}"
    status, _, _ = fetch("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(watch, safe=""))
    if status == 200:
        return watch, True, ""
    why = {401: "the video is private or does not allow embedding", 403: "the video does not allow embedding",
           404: "the video does not exist", 400: "the video does not exist"}.get(status, f"YouTube answered HTTP {status}")
    return watch, False, why


def yes_no(ok):
    return "" if ok is None else ("yes" if ok else "no")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("semester_dir", type=Path)
    p.add_argument("--csv", type=Path)
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = json.loads((a.semester_dir / "config.json").read_text(encoding="utf-8"))
    csv_path = a.csv or ROOT / cfg["form"]["responses_csv"]
    out = a.semester_dir / "links.csv"

    old = {}
    if out.exists():
        with open(out, encoding="utf-8-sig", newline="") as f:
            old = {(r["course"], r["school"], r["group"]): r for r in csv.DictReader(f)}

    latest = {}
    for r in read_rows(csv_path):  # sorted by timestamp, so the latest answer wins
        if r["group"].isdigit():
            latest[(r["course"], r["school"], str(int(r["group"])))] = r

    rows = []
    for (course, school, group), r in sorted(latest.items(), key=lambda kv: (kv[0][0], int(kv[0][2]), kv[0][1])):
        prev = old.get((course, school, group)) or {}
        kind, name, embed, pdf_ok, pdf_problem = check_pdf(r["pdf"])
        video_url, video_ok, video_problem = check_video(r["video"])
        rows.append({"course": course, "school": school, "group": group,
                     "pdf": r["pdf"], "pdf_kind": kind, "pdf_file": name, "pdf_embed": embed,
                     "pdf_ok": yes_no(pdf_ok), "pdf_problem": pdf_problem,
                     "pdf_override": prev.get("pdf_override", "") if prev.get("pdf") == r["pdf"] else "",
                     "video": r["video"], "video_url": video_url, "video_ok": yes_no(video_ok),
                     "video_problem": video_problem,
                     "video_override": prev.get("video_override", "") if prev.get("video") == r["video"] else ""})
        time.sleep(0.3)

    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    count = lambda col, val: sum(1 for r in rows if r[col] == val)  # noqa: E731
    print(f"{len(rows)} groups. PDF: {count('pdf_ok', 'yes')} showable, {count('pdf_ok', 'no')} wrong file, "
          f"{count('pdf_ok', '')} none given. Video: {count('video_ok', 'yes')} showable, "
          f"{count('video_ok', 'no')} wrong link, {count('video_ok', '')} none given.")
    print(f"wrote {out}")
    for r in rows:
        short = f"{r['course'].split()[-1]} {r['school'].split('(')[-1].rstrip(')')} group {r['group']}"
        if r["pdf_ok"] == "no" and not r["pdf_override"]:
            print(f"  {short}: PDF: {r['pdf_problem']}\n    {r['pdf']}")
        elif r["pdf_problem"] and not r["pdf_override"]:
            print(f"  {short}: PDF note: {r['pdf_problem']}")
        if r["video_ok"] == "no" and not r["video_override"]:
            print(f"  {short}: video: {r['video_problem']}\n    {r['video']}")


if __name__ == "__main__":
    main()
