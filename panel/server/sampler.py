"""The sampler: server health numbers for the Server health page (DESIGN.md 26.1).

Reads /proc (stat, meminfo, loadavg, uptime, net/dev), `shutil.disk_usage` and, for the services the owner named in
the server-watch setting SERVICES, whether the service is active (asked through `aipb.units`, read only). Nothing else is read and nothing is written outside
panel.sqlite, so removing the panel removes this too. The panel shows these numbers; it never alerts (playbooks do).

Rhythm: one sample every 5 seconds while at least one live page is open, one a minute otherwise. One sample a minute
is kept (7 days); after 24 hours the minutes are averaged into 5-minute points; a row cap keeps the table small.
Samples taken in between live only in a short in-memory list for the live chart."""
from __future__ import annotations

import collections
import os
import re
import shutil
import threading
import time

LIVE_SECONDS = 5
IDLE_SECONDS = 60
KEEP_SECONDS = 7 * 86400
FINE_SECONDS = 86400             # minute rows older than this are averaged into 5-minute rows
COARSE = 300
MAX_ROWS = 12000                 # hard cap on stored rows (7 days need about 3200)
MAINTENANCE_SECONDS = 600
SERVICE_REFRESH = 30
MEMORY_POINTS = 120              # live samples kept in memory (10 minutes at 5 s)
UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@:._-]{0,79}$")
MAX_UNITS = 12
FIELDS = ("cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx")

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    ts INTEGER NOT NULL, res INTEGER NOT NULL, cpu REAL, mem REAL, swap REAL, load1 REAL, load5 REAL, load15 REAL,
    disk REAL, rx REAL, tx REAL, PRIMARY KEY (ts, res));
"""


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


class Sampler:
    def __init__(self, db, layout=None, proc: str = "/proc", disk_path: str = "/", clock=time.time,
                 on_notice=None, on_sample=None):
        self.db, self.L, self.proc, self.disk_path, self.clock = db, layout, proc, disk_path, clock
        self.on_notice = on_notice          # callable(dict): important changes, for the live stream
        self.on_sample = on_sample          # callable(dict): every sample, for the live stream
        self.recent = collections.deque(maxlen=MEMORY_POINTS)
        self.latest: dict = {}
        self.services: dict = {}
        self._services_at = 0.0
        self._services_ok = True
        self._prev_cpu = None
        self._prev_net = None
        self._last_persist = 0.0
        self._last_maintenance = 0.0
        self._last_state: dict = {}
        self._interest = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        with self.db.lock:
            self.db.conn.executescript(SCHEMA)

    # --- reading the machine ----------------------------------------------------------------------
    def _cpu(self):
        try:
            parts = _read(os.path.join(self.proc, "stat")).split("\n", 1)[0].split()
            vals = [int(x) for x in parts[1:9]]
        except (OSError, ValueError, IndexError):
            return None
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        prev, self._prev_cpu = self._prev_cpu, (total, idle)
        if not prev or total <= prev[0]:
            return None
        return round(max(0.0, min(100.0, 100.0 * (1 - (idle - prev[1]) / (total - prev[0])))), 1)

    def _mem(self):
        try:
            m = {}
            for line in _read(os.path.join(self.proc, "meminfo")).splitlines():
                k, _, v = line.partition(":")
                m[k] = int(v.split()[0]) * 1024
        except (OSError, ValueError, IndexError):
            return {}
        total = m.get("MemTotal", 0)
        avail = m.get("MemAvailable", m.get("MemFree", 0))
        out = {"mem_total": total, "mem_available": avail}
        if total:
            out["mem"] = round(100.0 * (total - avail) / total, 1)
        st = m.get("SwapTotal", 0)
        out["swap_total"] = st
        out["swap"] = round(100.0 * (st - m.get("SwapFree", 0)) / st, 1) if st else None
        return out

    def _load(self):
        try:
            a = _read(os.path.join(self.proc, "loadavg")).split()
            return float(a[0]), float(a[1]), float(a[2])
        except (OSError, ValueError, IndexError):
            return None, None, None

    def _uptime(self):
        try:
            return int(float(_read(os.path.join(self.proc, "uptime")).split()[0]))
        except (OSError, ValueError, IndexError):
            return None

    def _disk(self):
        try:
            u = shutil.disk_usage(self.disk_path)
        except OSError:
            return None, 0
        denom = u.used + u.free   # what `df` calls Use%: space the owner can still use counts, reserved blocks do not
        return (round(100.0 * u.used / denom, 1) if denom else None), u.total

    def _net(self, now: float):
        rx = tx = 0
        try:
            for line in _read(os.path.join(self.proc, "net", "dev")).splitlines()[2:]:
                name, _, rest = line.partition(":")
                if name.strip() == "lo" or not rest:
                    continue
                f = rest.split()
                rx += int(f[0])
                tx += int(f[8])
        except (OSError, ValueError, IndexError):
            return None, None
        prev, self._prev_net = self._prev_net, (now, rx, tx)
        if not prev or now <= prev[0] or rx < prev[1] or tx < prev[2]:   # first sample, or a counter reset
            return None, None
        dt = now - prev[0]
        return round((rx - prev[1]) / dt), round((tx - prev[2]) / dt)

    # --- services (allowlist: only units the owner named in server-watch) ---------------------------
    def allowed_units(self) -> list:
        if self.L is None:
            return []
        from .health import server_watch_settings
        raw = server_watch_settings(self.L).get("SERVICES", "")
        units = []
        for u in re.split(r"[,\s]+", raw):
            if u and UNIT_RE.match(u) and u not in units:
                units.append(u)
        return units[:MAX_UNITS]

    def _services_now(self, now: float) -> dict:
        if now - self._services_at < SERVICE_REFRESH and self.services:
            return self.services
        self._services_at = now
        out = {}
        for unit in self.allowed_units():
            out[unit] = self._is_active(unit)
        self.services = out
        return out

    def _is_active(self, unit: str) -> str:
        from aipb import units   # core is the one place that talks to the service manager
        return units.service_state(unit)

    # --- one sample --------------------------------------------------------------------------------
    def sample(self) -> dict:
        """Take one sample now, remember it, and persist it when a minute has passed. Returns the sample."""
        with self._lock:
            now = self.clock()
            cpu = self._cpu()
            mem = self._mem()
            l1, l5, l15 = self._load()
            disk, disk_total = self._disk()
            rx, tx = self._net(now)
            s = {"ts": int(now), "cpu": cpu, "mem": mem.get("mem"), "swap": mem.get("swap"), "load1": l1, "load5": l5,
                 "load15": l15, "disk": disk, "rx": rx, "tx": tx, "uptime": self._uptime(),
                 "mem_total": mem.get("mem_total", 0), "mem_available": mem.get("mem_available", 0),
                 "swap_total": mem.get("swap_total", 0), "disk_total": disk_total, "cores": os.cpu_count() or 1,
                 "services": dict(self._services_now(now))}
            self.latest = s
            self.recent.append(s)
            if now - self._last_persist >= IDLE_SECONDS - 1.5:
                self._last_persist = now
                self._persist(s)
            if now - self._last_maintenance >= MAINTENANCE_SECONDS:
                self._last_maintenance = now
                self.maintain(now)
            self._notices(s)
        if self.on_sample:
            try:
                self.on_sample(s)
            except Exception:  # noqa: BLE001
                pass
        return s

    def _persist(self, s: dict) -> None:
        try:
            self.db.run("INSERT OR REPLACE INTO metrics(ts,res,cpu,mem,swap,load1,load5,load15,disk,rx,tx) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (s["ts"], IDLE_SECONDS) + tuple(s[k] for k in FIELDS))
        except Exception:  # noqa: BLE001  (a full disk or a closing database must not stop the panel)
            pass

    def _notices(self, s: dict) -> None:
        """Important changes only (a service stopped, a number crossed its threshold). Everything else is silent."""
        if not self.on_notice:
            return
        from . import health
        state = health.evaluate(s, health.thresholds(self.L))
        for key, st in state.items():
            before = self._last_state.get(key)
            self._last_state[key] = st
            if before is None or before == st:
                continue
            if st in ("warn", "problem"):
                self.on_notice({"kind": "threshold", "metric": key, "state": st})
            elif before in ("warn", "problem") and st == "ok":
                self.on_notice({"kind": "recovered", "metric": key})
        for unit, st in s["services"].items():
            key = "svc:" + unit
            before = self._last_state.get(key)
            self._last_state[key] = st
            if before is not None and before != st and st in ("failed", "inactive"):
                self.on_notice({"kind": "service", "unit": unit, "state": st})

    # --- storage -----------------------------------------------------------------------------------
    def maintain(self, now: float | None = None) -> None:
        """Average minute rows older than a day into 5-minute rows, drop rows older than 7 days, enforce the row cap."""
        now = self.clock() if now is None else now
        try:
            with self.db.lock:
                c = self.db.conn
                c.execute("BEGIN")
                try:
                    c.execute("DELETE FROM metrics WHERE ts < ?", (int(now - KEEP_SECONDS),))
                    old = c.execute("SELECT * FROM metrics WHERE res=? AND ts < ? ORDER BY ts", (IDLE_SECONDS, int(now - FINE_SECONDS))).fetchall()
                    buckets: dict = {}
                    for r in old:
                        buckets.setdefault(r["ts"] // COARSE * COARSE, []).append(r)
                    for start, rows in buckets.items():
                        vals = []
                        for k in FIELDS:
                            xs = [r[k] for r in rows if r[k] is not None]
                            vals.append(round(sum(xs) / len(xs), 2) if xs else None)
                        c.execute("INSERT OR REPLACE INTO metrics(ts,res,cpu,mem,swap,load1,load5,load15,disk,rx,tx) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (start, COARSE) + tuple(vals))
                    if old:
                        c.execute("DELETE FROM metrics WHERE res=? AND ts < ?", (IDLE_SECONDS, int(now - FINE_SECONDS)))
                    n = c.execute("SELECT COUNT(*) FROM metrics").fetchone()[0]
                    if n > MAX_ROWS:
                        c.execute("DELETE FROM metrics WHERE rowid IN (SELECT rowid FROM metrics ORDER BY ts LIMIT ?)", (n - MAX_ROWS,))
                    c.execute("COMMIT")
                except Exception:
                    c.execute("ROLLBACK")
                    raise
        except Exception:  # noqa: BLE001
            pass

    def history(self, seconds: int, now: float | None = None) -> list:
        now = self.clock() if now is None else now
        rows = self.db.all("SELECT ts,res,cpu,mem,swap,load1,load5,load15,disk,rx,tx FROM metrics WHERE ts >= ? ORDER BY ts",
                           (int(now - seconds),))
        out = [dict(r) for r in rows]
        last = out[-1]["ts"] if out else 0
        with self._lock:
            extra = [{"ts": s["ts"], "res": LIVE_SECONDS, **{k: s[k] for k in FIELDS}} for s in self.recent
                     if s["ts"] > last and s["ts"] >= now - seconds]
        return out + extra

    # --- thread ------------------------------------------------------------------------------------
    def interest(self, delta: int) -> None:
        """A live page opened (+1) or closed (-1): the rhythm follows."""
        with self._lock:
            self._interest = max(0, self._interest + delta)
        self._wake.set()

    @property
    def watchers(self) -> int:
        return self._interest

    def interval(self) -> int:
        return LIVE_SECONDS if self._interest > 0 else IDLE_SECONDS

    def _run(self):
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:  # noqa: BLE001
                pass
            deadline = time.monotonic() + self.interval()
            while not self._stop.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._wake.wait(min(left, 1.0))
                if self._wake.is_set():
                    self._wake.clear()
                    deadline = min(deadline, time.monotonic() + self.interval())

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="aipb-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
