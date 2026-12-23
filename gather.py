#!/usr/bin/env python3
"""Pull and push Gather 1.0 maps through Gather's HTTP API (standard library only).

    python gather.py list                     show every map in the space (id, name, size)
    python gather.py pull <mapId>             fetch a map into maps/<space>/<mapId>.json
    python gather.py status <mapId>           summarize local edits since the last pull
    python gather.py push <mapId> [--force]   upload the local copy back to Gather

Settings come from .env or the environment:
    GATHER_API_KEY   key generated at https://gather.town/apiKeys
    GATHER_SPACE_ID  the space part of the URL, e.g. aBc123XyZ/TAICA
    GATHER_API_BASE  optional, defaults to https://api.gather.town (used by tests)
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_env():
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def setting(name):
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing {name}. Copy .env.example to .env and fill it in.")
    return value


def normalize_space_id(raw):
    # The URL shows "<id>/<Name>" with the name URL-encoded; the API wants "<id>\<Name>".
    return urllib.parse.unquote(raw).replace("/", "\\")


def slug(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")


def file_paths(space, map_id):
    name = f"{slug(map_id)}.json"
    folder = slug(space)
    return (
        ROOT / "maps" / folder / name,  # working copy that Claude and you edit
        ROOT / ".gather" / "last-pull" / folder / name,  # what Gather had at the last pull/push
        ROOT / "backups" / folder,  # live copies saved before each push
    )


def canonical(obj):
    # Sorted keys and fixed indentation keep git diffs of map files readable.
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical(obj), encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def api(method, space, map_id=None, body=None):
    """Call the map endpoint for one map, or the list endpoint when map_id is None."""
    base = os.environ.get("GATHER_API_BASE", "https://api.gather.town").rstrip("/")
    url = f"{base}/api/v2/spaces/{urllib.parse.quote(space, safe='')}/maps"
    if map_id is not None:
        url += f"/{urllib.parse.quote(map_id, safe='')}"
    url += "?useV2Map=true"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "apiKey": setting("GATHER_API_KEY"),
            "Content-Type": "application/json",
            "User-Agent": "gather-map-sync/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:500]
        target = f"map '{map_id}'" if map_id is not None else f"map list of '{space}'"
        sys.exit(f"{method} {target} failed: HTTP {err.code} {detail}")
    except urllib.error.URLError as err:
        sys.exit(f"Could not reach {base}: {err.reason}")
    return json.loads(raw) if raw.strip() else None


def summarize(old, new):
    """Return one line per top-level field that differs, with object counts broken out."""
    lines = []
    for key in sorted(set(old) | set(new)):
        if key != "objects" and old.get(key) != new.get(key):
            lines.append(f"  changed: {key}")
    old_objs, new_objs = old.get("objects") or {}, new.get("objects") or {}
    if isinstance(old_objs, dict) and isinstance(new_objs, dict):
        added = new_objs.keys() - old_objs.keys()
        removed = old_objs.keys() - new_objs.keys()
        changed = [k for k in new_objs.keys() & old_objs.keys() if new_objs[k] != old_objs[k]]
        if added or removed or changed:
            lines.append(
                f"  objects: {len(added)} added, {len(removed)} removed, {len(changed)} changed"
            )
    elif old_objs != new_objs:
        lines.append("  changed: objects")
    return lines


def count_objects(game_map):
    return len(game_map.get("objects") or {})


def cmd_list(space):
    # Undocumented endpoint (found by probing in Nov 2026); returns every map in full.
    for m in api("GET", space):
        objs = m.get("objects") or {}
        print(f"{m.get('id')}\t{m.get('name')}\t{m.get('dimensions')}\t"
              f"{len(objs)} objects\t{len(m.get('nooks') or {})} private areas")


def cmd_pull(space, map_id, force):
    work, snap, _ = file_paths(space, map_id)
    if work.exists() and snap.exists() and not force:
        if read_json(work) != read_json(snap):
            sys.exit(
                f"{work.relative_to(ROOT)} has edits that were never pushed. "
                "Push them, or pull with --force to discard them."
            )
    live = api("GET", space, map_id)
    write_json(work, live)
    write_json(snap, live)
    print(f"Pulled '{map_id}' -> {work.relative_to(ROOT)} ({count_objects(live)} objects)")


def cmd_status(space, map_id):
    work, snap, _ = file_paths(space, map_id)
    if not (work.exists() and snap.exists()):
        sys.exit(f"No local copy of '{map_id}'. Run: python gather.py pull {map_id}")
    changes = summarize(read_json(snap), read_json(work))
    print("\n".join(changes) if changes else "No local changes.")


def cmd_push(space, map_id, force):
    work, snap, backup_dir = file_paths(space, map_id)
    if not (work.exists() and snap.exists()):
        sys.exit(f"No local copy of '{map_id}'. Run: python gather.py pull {map_id}")
    local, base = read_json(work), read_json(snap)
    changes = summarize(base, local)
    if not changes:
        print("No local changes; nothing pushed.")
        return
    print("Local changes:\n" + "\n".join(changes))

    live = api("GET", space, map_id)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = backup_dir / f"{slug(map_id)}-{stamp}.json"
    write_json(backup, live)

    remote_changes = summarize(base, live)
    if remote_changes and not force:
        sys.exit(
            "The map changed in Gather since the last pull (Mapmaker edits?):\n"
            + "\n".join(remote_changes)
            + f"\nLive copy saved to {backup.relative_to(ROOT)}. Nothing was pushed. "
            "Pull again and redo the edits, or push with --force to overwrite the live map."
        )

    api("POST", space, map_id, {"content": local})
    after = api("GET", space, map_id)
    write_json(work, after)
    write_json(snap, after)
    print(f"Pushed '{map_id}'. Previous live version saved to {backup.relative_to(ROOT)}")
    leftover = summarize(local, after)
    if leftover:
        print("Gather stored some fields differently from what was sent:\n" + "\n".join(leftover))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "pull", "status", "push"])
    parser.add_argument("map_id", nargs="?", help="room/map id as listed in Mapmaker (not used by list)")
    parser.add_argument("--space", help="space id, overrides GATHER_SPACE_ID")
    parser.add_argument("--force", action="store_true", help="pull: discard local edits; push: overwrite live changes")
    args = parser.parse_args()

    space = normalize_space_id(args.space or setting("GATHER_SPACE_ID"))
    if args.command == "list":
        cmd_list(space)
        return
    if not args.map_id:
        parser.error(f"{args.command} needs a map id; run 'python gather.py list' to see them")
    if args.command == "pull":
        cmd_pull(space, args.map_id, args.force)
    elif args.command == "status":
        cmd_status(space, args.map_id)
    else:
        cmd_push(space, args.map_id, args.force)


if __name__ == "__main__":
    main()
