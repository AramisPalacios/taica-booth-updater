#!/usr/bin/env python3
"""Hall maps for the 115-1 exhibition halls, and the desk that shows one beside the booth directory.

    python tools/hall_map.py semesters/115-1 render [--only HumanAI-1 ...]
    python tools/hall_map.py semesters/115-1 place [--only HumanAI-1 ...]

render: draws <semester>/halls/<KEY>/hall-map.png from the hall's background and layout.json: every
booth number in a badge, each room's name with its booth range, "You are here" at the booth
directory desk and the exit. The picture does not change when booths are refilled, so it is
uploaded once (Drive, shared with anyone who has the link) and its Drive file id goes in the
course's "hall_map_drive_id" in config.json.

place: edits the local copy of each course's booth map (pull it first): a second "Info booth"
(tag "hall-map"), mirrored across the exit from the booth directory desk, embeds the Drive
preview of the hall map; both desks get a TextV2 sign ("Booth directory", "Hall map"; tag
"hall-map"). The desk's tiles are made impassable like the directory desk's. Running it again
replaces what it placed before. tools/fill_booths.py leaves these objects alone.

room_rows() (used by tools/fill_booths.py for the directory note) lists the rooms row by row as they
lie on the hall map: rooms whose booths' centres are within 6 tiles of each other vertically share a row.
"""
import argparse
import base64
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T = 32
TAG = "hall-map"
CHAR_WIDTH = 0.144  # as in fill_booths.py: px per character per unit of TextV2 size
INK = (31, 35, 64)


def slug(text):
    import re
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")


def booth_centre(b):
    if b.get("nook"):
        x0, y0, x1, y1 = b["nook"]
        return (x0 + x1) / 2, (y0 + y1) / 2
    if "tv" in b:
        return b["tv"][0] + 2, b["tv"][1] + 2
    return b["x"] + 2, b["yw"] + 3


def _bands(values, gap=6):
    """Map each value to the index of its band: sorted values split where they jump by more than gap."""
    vs = sorted(set(values))
    band, out = 0, {}
    for i, v in enumerate(vs):
        if i and v - vs[i - 1] > gap:
            band += 1
        out[v] = band
    return out, band + 1


def rooms(layout):
    """The hall's rooms in booth order: dicts with name, first and last booth code, row (0 = top, from the
    rooms' centres grouped into bands), cx (centre column) and box (x0, y0, x1, y1, tiles) round its booths."""
    order, members = [], {}
    for b in layout["booths"]:
        name = b.get("building", "")
        if name not in members:
            order.append(name)
            members[name] = []
        members[name].append(b)
    out = []
    for name in order:
        pts = [booth_centre(b) for b in members[name]]
        boxes = [b.get("nook") or [*booth_centre(b), *booth_centre(b)] for b in members[name]]
        out.append({"name": name, "first": members[name][0]["code"], "last": members[name][-1]["code"],
                    "cx": sum(p[0] for p in pts) / len(pts), "cy": round(sum(p[1] for p in pts) / len(pts)),
                    "box": (min(p[0] for p in boxes), min(p[1] for p in boxes),
                            max(p[2] for p in boxes), max(p[3] for p in boxes))})
    rows, n = _bands([r["cy"] for r in out])
    for r in out:
        r["row"], r["rows"] = rows[r["cy"]], n
    return out


def room_rows(layout):
    """Lines for the directory note: the rooms row by row, top to bottom and left to right."""
    rs = rooms(layout)
    n = rs[0]["rows"] if rs else 0
    names = {1: ["Rooms"], 2: ["Top row", "Bottom row"], 3: ["Top row", "Middle row", "Bottom row"]}
    lines = []
    for i in range(n):
        row = sorted((r for r in rs if r["row"] == i), key=lambda r: r["cx"])
        head = names[n][i] if n in names else ("Top row" if i == 0 else "Bottom row" if i == n - 1 else f"Row {i + 1}")
        parts = [f"{r['name']} ({r['first']}–{r['last']})" if r["first"] != r["last"] else f"{r['name']} ({r['first']})"
                 for r in row]
        lines.append(f"{head}: {', '.join(parts)}")
    return lines


def load_layout(semester_dir, key):
    path = semester_dir / "halls" / key / "layout.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def font(size, bold=True, cjk=False):
    from PIL import ImageFont
    if cjk:  # Microsoft JhengHei: Chinese school names (it has Latin letters too)
        return ImageFont.truetype("msjhbd.ttc" if bold else "msjh.ttc", size)
    return ImageFont.truetype("arialbd.ttf" if bold else "arial.ttf", size)


PALETTE = [(31, 119, 180), (214, 39, 40), (44, 140, 60), (148, 103, 189), (200, 110, 20), (23, 150, 160),
           (190, 60, 140), (110, 110, 30), (90, 90, 90), (140, 86, 75), (60, 60, 170), (170, 40, 90),
           (20, 110, 110), (120, 60, 160), (160, 120, 0), (0, 100, 180)]


def booth_groups(semester_dir, key):
    """{booth code: (school abbreviation, group number)} from assignments.csv, and {abbreviation: form choice}."""
    import csv
    import re
    with open(semester_dir / "assignments.csv", encoding="utf-8-sig", newline="") as f:
        at = {r["booth"] or r["slot"]: (r["school"], r["group"]) for r in csv.DictReader(f) if r["space"] == key}
    names = {}
    with open(semester_dir / "responses.csv", encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        col = next(i for i, h in enumerate(next(rows)) if h.startswith("School"))
        for r in rows:
            m = re.search(r"\(([^)]+)\)\s*$", r[col]) if col < len(r) else None
            if m:
                names[m.group(1)] = re.sub(r"\s*\([^)]*\)\s*$", "", r[col]).strip()
    return at, names


def fitted(d, text, size, width, bold=True):
    """The largest font up to size at which text fits in width px."""
    while size > 8 and d.textbbox((0, 0), text, font=font(size, bold))[2] > width:
        size -= 1
    return font(size, bold)


def render(semester_dir, c, width=2400, groups=False):
    from PIL import Image, ImageDraw
    key = c["key"]
    layout = load_layout(semester_dir, key)
    at, names = booth_groups(semester_dir, key) if groups else ({}, {})
    schools = sorted({v[0] for v in at.values()}, key=lambda a: min(int(b) for b, v in at.items() if v[0] == a))
    colour = {a: PALETTE[i % len(PALETTE)] for i, a in enumerate(schools)}
    bg = Image.open(semester_dir / "halls" / key / "background.png").convert("RGB")
    W, H = layout["dimensions"]
    s = width / (W * T)  # px per map px
    t = T * s            # px per tile
    bg = bg.resize((width, round(H * T * s)), Image.LANCZOS)
    bg = Image.blend(bg, Image.new("RGB", bg.size, (255, 255, 255)), 0.35)
    cols = 2
    legend_rows = (len(schools) + cols - 1) // cols
    head = 150 + (legend_rows * 52 + 30 if schools else 0)
    img = Image.new("RGB", (width, bg.height + head), (246, 244, 238))
    img.paste(bg, (0, head))
    d = ImageDraw.Draw(img)

    def px(x, y):
        return x * t, y * t + head

    d.text((40, 28), f"{c.get('directory_title', c['course_en'])}: hall map", font=font(52), fill=INK)
    if schools:
        d.text((40, 94), "Each booth shows its number, school and group, in the school's colour. Booths of one "
               "school are together.", font=font(30, bold=False), fill=INK)
        for i, a in enumerate(schools):
            codes = sorted(int(b) for b, v in at.items() if v[0] == a)
            x, y = 40 + (i % cols) * (width // cols), 150 + (i // cols) * 52
            d.rounded_rectangle((x, y, x + 34, y + 34), radius=6, fill=colour[a])
            rng = f"booth {codes[0]}" if len(codes) == 1 else f"booths {codes[0]}–{codes[-1]}"
            d.text((x + 48, y + 2), f"{a}  {names.get(a, '')}: {len(codes)} group{'s' * (len(codes) > 1)}, {rng}",
                   font=font(28, cjk=True), fill=INK)
    else:
        d.text((40, 94), "Find the group's booth number at the booth directory desk (blue pin), then walk to that "
               "number. The number is also on each booth's stage.", font=font(28, bold=False), fill=INK)
    # rooms: outline and a name tab with the booth range
    for room in rooms(layout):
        name, first, last, (x0, y0, x1, y1) = room["name"], room["first"], room["last"], room["box"]
        a, b = px(x0 - 0.6, y0 - 0.6)
        e, f = px(x1 + 0.6, y1 + 0.6)
        d.rounded_rectangle((a, b, e, f), radius=10, outline=(92, 52, 40), width=4)
        text = f"{name}  {first}–{last}" if first != last else f"{name}  {first}"
        fnt = font(max(20, round(t * 1.25)))
        tw, th = d.textbbox((0, 0), text, font=fnt)[2:]
        tx, ty = (a + e) / 2 - tw / 2, b - th - 14
        if ty < head + 2:
            ty = b + 6
        d.rounded_rectangle((tx - 10, ty - 6, tx + tw + 10, ty + th + 8), radius=8, fill=(92, 52, 40))
        d.text((tx, ty), text, font=fnt, fill=(255, 250, 240))
    # booth numbers
    r = max(13, t * 1.25)
    fnt, fnt3 = font(round(r * 1.15)), font(round(r * 0.85))
    for bth in layout["booths"]:
        cx, cy = px(*booth_centre(bth))
        if bth["code"] in at and bth.get("nook"):  # a card over the booth's mat: number, school, group
            a, g = at[bth["code"]]
            x0, y0 = px(bth["nook"][0] + 0.15, bth["nook"][1] + 0.15)
            x1, y1 = px(bth["nook"][2] - 0.15, bth["nook"][3] - 0.15)
            d.rounded_rectangle((x0, y0, x1, y1), radius=8, fill=colour[a], outline=(255, 255, 255), width=3)
            w = x1 - x0 - 10
            d.text((x0 + 6, y0 + 4), bth["code"], font=font(round(t * 0.8)), fill=(255, 255, 255))
            d.text(((x0 + x1) / 2, y0 + (y1 - y0) * 0.55), a, font=fitted(d, a, round(t * 1.1), w),
                   fill=(255, 255, 255), anchor="mm")
            g = f"Group {g}"
            d.text(((x0 + x1) / 2, y0 + (y1 - y0) * 0.82), g, font=fitted(d, g, round(t * 0.8), w, bold=False),
                   fill=(255, 255, 255), anchor="mm")
            continue
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=INK, outline=(255, 255, 255), width=3)
        d.text((cx, cy), bth["code"], font=fnt if len(bth["code"]) < 3 else fnt3, fill=(255, 255, 255), anchor="mm")
    # you are here (the hall-map desk), the booth directory desk, and the exit
    ix, iy = layout["info"]
    mx = mirrored_x(layout, ix, 3)
    for x, text, colour in ((mx, "You are here: hall map", (214, 40, 40)), (ix, "Booth directory", (40, 80, 170))):
        cx, cy = px(x + 1.5, iy + 1.5)
        d.ellipse((cx - 22, cy - 22, cx + 22, cy + 22), fill=colour, outline=(255, 255, 255), width=4)
        label(d, text, cx, cy, colour, side="left" if x < ix else "right")
    ex = sum(e[0] for e in layout["exits"]) / len(layout["exits"]) + 0.5
    ey = max(e[1] for e in layout["exits"])
    cx, cy = px(ex, ey)
    label(d, "Exit to the TAICA campus", cx, cy - 6, (40, 110, 60))
    out = semester_dir / "halls" / key / "hall-map.png"
    img.save(out, optimize=True)
    print(f"{out} ({img.width}x{img.height})")


def mirrored_x(layout, x, w):
    """Left column of a w-tile object mirrored across the centre line of the hall's exit."""
    ex = sum(e[0] for e in layout["exits"]) / len(layout["exits"]) + 0.5
    return round(2 * ex - x - w)


def label(d, text, cx, y, fill, side="above"):
    """A white-on-colour tag: above (x, y), or left or right of a pin centred there."""
    fnt = font(30)
    tw, th = d.textbbox((0, 0), text, font=fnt)[2:]
    if side == "above":
        x0, y0 = cx - tw / 2, y - th - 12
    else:
        x0, y0 = (cx - 36 - tw if side == "left" else cx + 36), y - th / 2 - 2
    x0 = min(max(18, x0), d.im.size[0] - tw - 18)
    d.rounded_rectangle((x0 - 10, y0 - 6, x0 + tw + 10, y0 + th + 8), radius=8, fill=fill)
    d.text((x0, y0), text, font=fnt, fill=(255, 255, 255))


def sign(objs, text, cx, y, z, colour):
    """A TextV2 centred on tile column cx (may be fractional) at row y."""
    size = 100
    w = len(text) * size * CHAR_WIDTH / T  # tiles
    x = int(cx - w / 2)
    k = "H" + uuid.uuid4().hex[:3]
    while k in objs:
        k = "H" + uuid.uuid4().hex[:3]
    objs[k] = {"_name": "TextV2", "_tags": [TAG], "templateId": "Text V2", "id": f"Text V2_{uuid.uuid4()}",
               "type": 0, "x": x, "y": y, "width": 2, "height": 2, "offsetX": round((cx - w / 2 - x) * T, 2),
               "orientation": 0, "color": "default", "normal": "/images/text-tool-thumbnail.png",
               "properties": {}, "zIndex": z, "text": {"text": text, "font": "dmsans", "size": size, "color": colour}}
    if not objs[k]["offsetX"]:
        del objs[k]["offsetX"]  # Gather drops zero offsets (and offsetY is 0, so it is left out)


def place(semester_dir, c):
    key = c["key"]
    layout = load_layout(semester_dir, key)
    if not c.get("hall_map_drive_id"):
        sys.exit(f"{key}: no hall_map_drive_id in config.json; upload halls/{key}/hall-map.png first")
    url = f"https://drive.google.com/file/d/{c['hall_map_drive_id']}/preview"
    map_file = ROOT / "maps" / slug(c["space"].replace("/", "\\")) / f"{slug(c['showcase_map'])}.json"
    m = json.loads(map_file.read_text(encoding="utf-8"))
    objs = m["objects"]
    W, H = m["dimensions"]
    coll = bytearray(base64.b64decode(m["collisions"]))
    for k in [k for k, o in objs.items() if TAG in (o.get("_tags") or [])]:
        o = objs.pop(k)
        if o["_name"] == "Info booth":  # free the tiles it blocked
            for yy in range(o["y"], o["y"] + o["height"]):
                for xx in range(o["x"], o["x"] + o["width"]):
                    coll[yy * W + xx] = layout_coll(layout, W, xx, yy)
    desk = next(o for o in objs.values() if "hall-directory" in (o.get("_tags") or []))
    ix, iy, w, h = desk["x"], desk["y"], desk["width"], desk["height"]
    mx = mirrored_x(layout, ix, w)
    # the mirrored footprint must be free floor with no object on it (go-karts and their stations aside)
    for yy in range(iy, iy + h):
        for xx in range(mx, mx + w):
            if coll[yy * W + xx]:
                sys.exit(f"{key}: tile ({xx}, {yy}) of the hall-map desk is impassable; pick another place")
    for o in objs.values():
        if o.get("_name", "").lower().startswith(("go-kart", "gokart")) or "kart" in o.get("_name", "").lower():
            continue
        if o["x"] < mx + w and o["x"] + o.get("width", 1) > mx and o["y"] < iy + h and o["y"] + o.get("height", 1) > iy:
            sys.exit(f"{key}: {o['_name']} at ({o['x']}, {o['y']}) is in the way of the hall-map desk")
    k = "H" + uuid.uuid4().hex[:3]
    objs[k] = {**{f: v for f, v in desk.items() if f not in ("_tags", "id", "properties", "previewMessage")},
               "x": mx, "id": f"{desk.get('templateId', 'Info booth')}_{uuid.uuid4()}", "_tags": [TAG],
               "type": 1, "properties": {"url": url},
               "previewMessage": "Press X for the hall map: where each booth number is"}
    for yy in range(iy, iy + h):   # block the same tiles as the directory desk, mirrored
        for xx in range(w):
            coll[yy * W + mx + xx] = coll[yy * W + ix + w - 1 - xx]
    colour = "#FFFFFF"  # readable on the dark carpets and the brown floors
    sign(objs, "Booth directory", ix + w / 2, iy - 1, desk["zIndex"] + 1, colour)
    sign(objs, "Hall map", mx + w / 2, iy - 1, desk["zIndex"] + 1, colour)
    m["collisions"] = base64.b64encode(bytes(coll)).decode()
    map_file.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{map_file}: hall-map desk at ({mx}, {iy}), directory desk at ({ix}, {iy})")


def layout_coll(layout, W, x, y):
    return base64.b64decode(layout["collisions"])[y * W + x]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("semester_dir", type=Path)
    p.add_argument("step", choices=["render", "place"])
    p.add_argument("--only", nargs="+", metavar="KEY")
    p.add_argument("--groups", action="store_true",
                   help="render: show each booth's school and group from assignments.csv (refill, then re-upload)")
    p.add_argument("--width", type=int, default=2400, help="render: picture width in px")
    a = p.parse_args()
    cfg = json.loads((a.semester_dir / "config.json").read_text(encoding="utf-8"))
    for c in cfg["courses"]:
        if (a.only and c["key"] not in a.only) or not load_layout(a.semester_dir, c["key"]):
            continue
        render(a.semester_dir, c, a.width, a.groups) if a.step == "render" else place(a.semester_dir, c)


if __name__ == "__main__":
    main()
