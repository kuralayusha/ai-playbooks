"""Mock services for channel tests: a tiny SMTP server and an HTTP server (Telegram, ntfy, webhooks)."""
import base64
import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockSMTP:
    """Plain SMTP (no TLS) with AUTH PLAIN/LOGIN. Accepts user/pass given at start."""

    def __init__(self, user="me@example.com", password="good-pass"):
        self.messages = []
        self.creds = (user, password)
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def w(self, s):
                self.wfile.write((s + "\r\n").encode())

            def handle(self):
                self.w("220 mock ESMTP")
                data, buf = False, []
                while True:
                    raw = self.rfile.readline()
                    if not raw:
                        return
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if data:
                        if line == ".":
                            data = False
                            outer.messages.append("\n".join(buf))
                            buf = []
                            self.w("250 OK queued")
                        else:
                            buf.append(line[1:] if line.startswith("..") else line)
                        continue
                    cmd = line.upper()
                    if cmd.startswith("EHLO"):
                        self.w("250-mock")
                        self.w("250 AUTH PLAIN LOGIN")
                    elif cmd.startswith("AUTH PLAIN"):
                        parts = line.split()
                        if len(parts) < 3:
                            self.w("334 ")
                            parts.append(self.rfile.readline().decode().strip())
                        _, u, p = base64.b64decode(parts[2]).decode().split("\0")
                        self.w("235 OK" if (u, p) == outer.creds else "535 5.7.8 Bad credentials")
                    elif cmd.startswith("AUTH LOGIN"):
                        self.w("334 VXNlcm5hbWU6")
                        u = base64.b64decode(self.rfile.readline().strip()).decode()
                        self.w("334 UGFzc3dvcmQ6")
                        p = base64.b64decode(self.rfile.readline().strip()).decode()
                        self.w("235 OK" if (u, p) == outer.creds else "535 5.7.8 Bad credentials")
                    elif cmd.startswith("DATA"):
                        self.w("354 go ahead")
                        data = True
                    elif cmd.startswith("QUIT"):
                        self.w("221 bye")
                        return
                    else:
                        self.w("250 OK")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class MockHTTP:
    """Records requests. Telegram: token 'good-token' works; getUpdates returns one chat.
    /status/<code> answers with that code; everything else 200."""

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, obj=None):
                body = json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw.decode()
                outer.requests.append({"method": self.command, "path": self.path,
                                       "headers": dict(self.headers), "json": body})
                if self.path.startswith("/bot"):
                    token, method = self.path[4:].split("/", 1)
                    if token != "good-token":
                        return self._reply(401, {"ok": False, "description": "Unauthorized"})
                    if method.startswith("getUpdates"):
                        return self._reply(200, {"ok": True, "result": [
                            {"update_id": 1, "message": {"chat": {"id": 4242, "first_name": "Yusha",
                                                                  "username": "yusha", "type": "private"},
                                                         "text": "/start"}}]})
                    if body and str(body.get("chat_id")) == "999":
                        return self._reply(400, {"ok": False, "description": "Bad Request: chat not found"})
                    return self._reply(200, {"ok": True, "result": {"message_id": 1}})
                if self.path.startswith("/status/"):
                    return self._reply(int(self.path.split("/")[2]), {"error": "x"})
                return self._reply(200, {"ok": True})

            do_GET = do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
