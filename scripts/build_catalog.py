#!/usr/bin/env python3
"""Generate core/catalog.json from playbooks/*/playbook.json. Standard library only.

    python3 scripts/build_catalog.py           write the file
    python3 scripts/build_catalog.py --check   exit 1 if it is stale (tests do the same)
"""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "core", "lib"))

from aipb import catalog  # noqa: E402

PATH = os.path.join(REPO, "core", "catalog.json")


def text() -> str:
    return json.dumps(catalog.generated(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv) -> int:
    new = text()
    if "--check" in argv:
        old = open(PATH, encoding="utf-8").read() if os.path.exists(PATH) else ""
        if old != new:
            print("core/catalog.json is stale: run python3 scripts/build_catalog.py", file=sys.stderr)
            return 1
        return 0
    with open(PATH, "w", encoding="utf-8") as f:
        f.write(new)
    print(f"wrote {PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
