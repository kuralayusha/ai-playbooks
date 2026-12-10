#!/usr/bin/env python3
"""Mirror the canonical panel schemas into the core. Standard library only.

    python3 scripts/sync_schema.py           copy panel/schema/{panel-1,requires-1}.json to core/schema/
    python3 scripts/sync_schema.py --check   change nothing; exit 1 if core/schema/ differs (tests do the same)

panel/schema/ is canonical; core/schema/ is the copy the installed core validates against (DESIGN.md 26.7).
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "panel", "schema")
DST = os.path.join(REPO, "core", "schema")
NAMES = ("panel-1.json", "requires-1.json")


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def main(argv) -> int:
    check = "--check" in argv
    stale = []
    for name in NAMES:
        src = read(os.path.join(SRC, name))
        if src is None:
            print(f"panel/schema/{name} is missing", file=sys.stderr)
            return 2
        if read(os.path.join(DST, name)) == src:
            continue
        stale.append(name)
        if not check:
            os.makedirs(DST, exist_ok=True)
            with open(os.path.join(DST, name), "wb") as f:
                f.write(src)
    if check:
        if stale:
            print(f"core/schema/ is stale ({', '.join(stale)}): run python3 scripts/sync_schema.py", file=sys.stderr)
            return 1
        return 0
    print("updated " + ", ".join(f"core/schema/{n}" for n in stale) if stale else "core/schema/ already up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
