"""Helpers for the stage 4 tests (sampler, live stream, health, usage and schedule pages): a fake /proc, synthetic
history rows, a fake `systemctl is-active`, an AI-usage transcript folder and a ready-made browser session."""
import hashlib
import json
import math
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_env import PanelEnv, REPO  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_IS_ACTIVE = os.path.join(HERE, "fake_is_active")
SERVER_WATCH = os.path.join(REPO, "playbooks", "server-watch")
sys.path.insert(0, os.path.join(os.path.dirname(HERE)))


def write_proc(root, cpu=(100, 0, 50, 800, 10, 0, 0, 0), mem_total=8_000_000, mem_avail=4_000_000, swap_total=2_000_000, swap_free=1_500_000,
               load=(0.5, 0.4, 0.3), uptime=3600.5, rx=1000, tx=500):
    os.makedirs(os.path.join(root, "net"), exist_ok=True)
    with open(os.path.join(root, "stat"), "w") as f:
        f.write("cpu  " + " ".join(str(x) for x in cpu) + " 0 0\ncpu0 1 2 3 4 5 6 7 8\n")
    with open(os.path.join(root, "meminfo"), "w") as f:
        f.write(f"MemTotal:       {mem_total} kB\nMemFree:        1 kB\nMemAvailable:   {mem_avail} kB\nSwapTotal:      {swap_total} kB\nSwapFree:       {swap_free} kB\n")
    with open(os.path.join(root, "loadavg"), "w") as f:
        f.write(f"{load[0]} {load[1]} {load[2]} 1/100 12345\n")
    with open(os.path.join(root, "uptime"), "w") as f:
        f.write(f"{uptime} 100.0\n")
    with open(os.path.join(root, "net", "dev"), "w") as f:
        f.write("Inter-|   Receive\n face |bytes packets\n"
                f"    lo: 999999 1 0 0 0 0 0 0 999999 1 0 0 0 0 0 0\n  eth0: {rx} 1 0 0 0 0 0 0 {tx} 1 0 0 0 0 0 0\n")
    return root


def seed_metrics(db_path, now=None, days=7):
    """Synthetic history in panel.sqlite: 1-minute rows for the last day, 5-minute rows before that. Disk creeps up to
    90 % (over the 85 % default warning) so the charts show a reference line being crossed."""
    now = int(now or time.time())
    from server.sampler import SCHEMA
    conn = sqlite3.connect(db_path, timeout=20)
    conn.executescript(SCHEMA)
    rows = []
    t = now - days * 86400
    while t < now:
        res = 60 if t >= now - 86400 else 300
        x = (t - (now - days * 86400)) / (days * 86400)
        h = (t % 86400) / 86400
        rows.append((t // res * res, res, round(max(1.0, 30 + 20 * math.sin(h * 2 * math.pi) + 8 * math.sin(t / 700)), 1), round(55 + 12 * math.sin(h * 6.28 + 1), 1),
                     round(10 + 8 * x, 1), round(1.2 + math.sin(t / 3000) + 0.3, 2), round(1.1 + math.sin(t / 5000) * 0.8 + 0.4, 2),
                     round(1.0 + math.sin(t / 9000) * 0.5 + 0.3, 2), round(70 + 20 * x, 1), round(20000 + 15000 * math.sin(t / 2500) ** 2),
                     round(8000 + 6000 * math.sin(t / 3100) ** 2)))
        t += res
    conn.executemany("INSERT OR REPLACE INTO metrics(ts,res,cpu,mem,swap,load1,load5,load15,disk,rx,tx) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return len(rows)


def add_session(db_path, sid="test-session-cookie-" + "x" * 30):
    """A signed-in session written straight into panel.sqlite (what the sign-in would have stored); returns the cookie value."""
    now = time.time()
    conn = sqlite3.connect(db_path, timeout=20)
    conn.execute("INSERT OR REPLACE INTO sessions(id_hash,created,last_seen,expires,ip,agent,via_link) VALUES(?,?,?,?,?,?,0)",
                 (hashlib.sha256(sid.encode()).hexdigest(), now, now, now + 86400, "127.0.0.1", "test"))
    conn.commit()
    conn.close()
    return sid


def transcripts(folder, now=None, hours_ago=(1, 30, 70, 130), limit_hours_ago=2):
    """Claude Code style session files: usage counters (and one hostile text that must never be read), plus a limit event."""
    import datetime
    now = now or datetime.datetime.now(datetime.timezone.utc)
    os.makedirs(os.path.join(folder, "proj"), exist_ok=True)
    lines = []
    for i, h in enumerate(hours_ago):
        ts = (now - datetime.timedelta(hours=h)).isoformat().replace("+00:00", "Z")
        lines.append(json.dumps({"timestamp": ts, "requestId": f"r{i}", "message": {"id": f"m{i}", "model": "claude-test-1", "content": "<script>alert('tx')</script> SECRET-PROMPT-TEXT",
                                                                                     "usage": {"input_tokens": 100 * (i + 1), "output_tokens": 1000 * (i + 1), "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 700}}}))
    ts = (now - datetime.timedelta(hours=limit_hours_ago)).isoformat().replace("+00:00", "Z")
    reset = int((now - datetime.timedelta(hours=limit_hours_ago)).timestamp()) + 3 * 3600 + 40 * 60
    lines.append(json.dumps({"timestamp": ts, "isApiErrorMessage": True, "message": {"content": [{"text": f"Claude AI usage limit reached|{reset}"}]}}))
    with open(os.path.join(folder, "proj", "s1.jsonl"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return folder
