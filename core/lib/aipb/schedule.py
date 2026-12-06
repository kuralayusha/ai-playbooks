"""Scheduling backend. Playbooks never touch crontab directly; see DESIGN.md §4 and §13.

Every line we own ends with '# ai-playbook:<marker>', so we can always find and remove it.
"""
from __future__ import annotations

import os
import shutil
import subprocess

from .util import AipbError

TAG = "# ai-playbook:"


class Cron:
    name = "cron"

    def __init__(self):
        self.bin = os.environ.get("AIPB_CRONTAB") or shutil.which("crontab")
        if not self.bin:
            raise AipbError("crontab command not found.",
                            "Install cron (Debian/Ubuntu: apt-get install cron; RHEL: dnf install cronie).")

    def _read(self) -> list:
        r = subprocess.run([self.bin, "-l"], capture_output=True, text=True)
        if r.returncode != 0:
            if "no crontab" in (r.stderr + r.stdout).lower():
                return []
            raise AipbError(f"Could not read crontab: {r.stderr.strip()}")
        return r.stdout.splitlines()

    def _write(self, lines: list) -> None:
        if not any(l.strip() for l in lines):
            # Nothing left (not even comments): remove the crontab entirely, as it was before us.
            r = subprocess.run([self.bin, "-r"], capture_output=True, text=True)
            if r.returncode != 0 and "no crontab" not in (r.stderr + r.stdout).lower():
                raise AipbError(f"Could not clear crontab: {r.stderr.strip()}")
            return
        r = subprocess.run([self.bin, "-"], input="\n".join(lines) + "\n", capture_output=True, text=True)
        if r.returncode != 0:
            raise AipbError(f"Could not write crontab: {r.stderr.strip()}")

    @staticmethod
    def _owns(line: str, marker: str) -> bool:
        return line.rstrip().endswith(TAG + marker)

    def add(self, marker: str, spec: str, command: str) -> None:
        if "%" in command or "\n" in command:
            raise AipbError("Cron command may not contain '%' or line breaks.")
        if len(spec.split()) != 5:
            raise AipbError(f"Invalid cron schedule: {spec!r}")
        lines = [l for l in self._read() if not self._owns(l, marker)]
        lines.append(f"{spec} {command} {TAG}{marker}")
        self._write(lines)

    def remove(self, marker: str) -> bool:
        lines = self._read()
        kept = [l for l in lines if not self._owns(l, marker)]
        if len(kept) == len(lines):
            return False
        self._write(kept)
        return True

    def markers(self) -> list:
        out = []
        for l in self._read():
            s = l.rstrip()
            if TAG in s:
                out.append(s.rsplit(TAG, 1)[1].strip())
        return out


def backend():
    return Cron()
