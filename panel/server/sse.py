"""The live stream (Server-Sent Events) for the Server health page (DESIGN.md 26.1, 26.11).

One-way, text only. Events:
  sample  the newest health numbers (every 5 s while a page is listening); the page updates its numbers silently
  notice  an important change only (a threshold crossed, a service stopped, an incident opened); the page announces
          these in its single polite live region. Nothing else is ever announced.
The browser closes the stream when its tab is hidden or the owner pauses it; with nobody listening the sampler
drops back to one sample a minute. A stream also ends when its session is revoked, expires or goes idle: a
stream never keeps a session alive on its own. Every string leaves through the same masker as the JSON API."""
from __future__ import annotations

import json
import queue
import select
import socket
import threading
import time

from . import security

MAX_STREAMS = 8
KEEPALIVE = 10          # seconds between comment lines that keep proxies from closing an idle stream
SESSION_CHECK = 15
MAX_LIFETIME = 600      # the browser reconnects by itself; this bounds how long one thread is held
INCIDENT_CHECK = 10
QUEUE_SIZE = 40


class Hub:
    def __init__(self, panel):
        self.panel = panel
        self.closed = False
        self._subs: set = set()
        self._lock = threading.Lock()
        self._incidents = None     # set of (playbook, key) seen open; None until the first look (no notice for what was already open)
        self._incidents_at = 0.0

    # --- subscribers ------------------------------------------------------------------------------
    def count(self) -> int:
        with self._lock:
            return len(self._subs)

    def subscribe(self):
        with self._lock:
            if self.closed or len(self._subs) >= MAX_STREAMS:
                return None
            q = queue.Queue(QUEUE_SIZE)
            self._subs.add(q)
        self.panel.sampler.interest(+1)
        return q

    def unsubscribe(self, q) -> None:
        with self._lock:
            had = q in self._subs
            self._subs.discard(q)
        if had:
            self.panel.sampler.interest(-1)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            subs = list(self._subs)
        for q in subs:
            self._put(q, None)

    @staticmethod
    def _put(q, item) -> None:
        try:
            q.put_nowait(item)
        except queue.Full:
            try:
                q.get_nowait()       # a slow listener loses its oldest item, never blocks the sampler
                q.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass

    def publish(self, event: str, data: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        if not subs:
            return
        line = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
        for q in subs:
            self._put(q, line)

    # --- what the sampler hands us ------------------------------------------------------------------
    def on_sample(self, s: dict) -> None:
        if not self.count():
            return
        self.publish("sample", compact(s))
        self._check_incidents()

    def on_notice(self, n: dict) -> None:
        if not self.count():
            return
        mask = self.panel.masker()
        self.publish("notice", security.sanitize(n, mask))

    def _check_incidents(self) -> None:
        now = time.monotonic()
        if now - self._incidents_at < INCIDENT_CHECK:
            return
        self._incidents_at = now
        try:
            from aipb import api
            rows = api.open_incidents(self.panel.L)
        except Exception:  # noqa: BLE001
            return
        seen = {(r["playbook"], r["key"]) for r in rows}
        if self._incidents is not None:
            for r in rows:
                if (r["playbook"], r["key"]) not in self._incidents:
                    self.on_notice({"kind": "incident", "playbook": r["playbook"], "title": r["title"], "severity": r["severity"]})
        self._incidents = seen


def compact(s: dict) -> dict:
    keys = ("ts", "cpu", "mem", "swap", "load1", "load5", "load15", "disk", "rx", "tx", "uptime", "mem_available", "services")
    return {k: s.get(k) for k in keys}


def _peer_gone(sock) -> bool:
    """True when the browser closed its end: the socket is readable and a peek returns nothing."""
    try:
        r, _, _ = select.select([sock], [], [], 0)
        # socket.socket.recv peeks at the raw stream: an SSLSocket (direct mode) refuses flags on its own recv
        return bool(r) and socket.socket.recv(sock, 1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def _session_alive(panel, id_hash: str) -> bool:
    """Same rules as auth.Auth.session, without touching last_seen."""
    row = panel.db.one("SELECT created, last_seen, expires FROM sessions WHERE id_hash=?", (id_hash,))
    if not row:
        return False
    now = panel.clock()
    from . import auth
    return row["expires"] >= now and row["last_seen"] + auth.SESSION_IDLE >= now


def stream(handler, panel, id_hash: str) -> str:
    """Serve one stream on this request thread until the browser goes away. Returns the access-log route name."""
    hub = panel.hub
    q = hub.subscribe()
    if q is None:
        handler._json(503, {"error": "too_many_streams"}, {"Retry-After": "15"})
        return "api.live.full"
    h = handler
    h.close_connection = True
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Connection", "close")
    h.send_header("X-Accel-Buffering", "no")
    for k, v in security.COMMON_HEADERS:
        h.send_header(k, v)
    h.end_headers()
    h._status = 200
    started = last_check = time.monotonic()
    try:
        h.wfile.write(b"retry: 5000\n\n")
        first = panel.sampler.latest
        if first:
            h.wfile.write(("event: sample\ndata: " + json.dumps(compact(first), separators=(",", ":")) + "\n\n").encode("utf-8"))
        h.wfile.flush()
        idle = 0
        while not hub.closed:
            try:
                item = q.get(timeout=1)
                idle = 0
            except queue.Empty:
                if _peer_gone(h.connection):   # the browser closed the stream (paused, hidden tab, left the page)
                    break
                idle += 1
                if idle < KEEPALIVE:
                    continue
                idle, item = 0, ": ping\n\n"
            if item is None:
                break
            h.wfile.write(item.encode("utf-8"))
            h.wfile.flush()
            now = time.monotonic()
            if now - started > MAX_LIFETIME:
                break
            if now - last_check >= SESSION_CHECK:
                last_check = now
                if not _session_alive(panel, id_hash):
                    break
    except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
        pass
    finally:
        hub.unsubscribe(q)
    return "api.live"
