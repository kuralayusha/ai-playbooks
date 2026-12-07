"""Telegram Bot API stand-in for approval tests: sendMessage (with reply_markup), getUpdates with an
update queue and offset handling, answerCallbackQuery, editMessageText. Token 'good-token' works."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockTelegram:
    def __init__(self):
        self.requests = []      # every call: {"method": name, "json": body}
        self.updates = []       # queued updates (dicts with update_id)
        self.messages = {}      # message_id -> {"text", "reply_markup"}
        self.answers = []       # answerCallbackQuery bodies
        self._next_id = 100
        self._uid = 0
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else {}
                if not self.path.startswith("/bot"):
                    return self._reply(404, {"ok": False})
                token, method = self.path[4:].split("/", 1)
                if token != "good-token":
                    return self._reply(401, {"ok": False, "description": "Unauthorized"})
                with outer.lock:
                    outer.requests.append({"method": method, "json": body})
                    if method == "sendMessage":
                        outer._next_id += 1
                        outer.messages[outer._next_id] = {"text": body["text"],
                                                          "reply_markup": body.get("reply_markup")}
                        return self._reply(200, {"ok": True, "result": {"message_id": outer._next_id}})
                    if method == "getUpdates":
                        off = body.get("offset", 0)
                        outer.updates = [u for u in outer.updates if u["update_id"] >= off]
                        return self._reply(200, {"ok": True, "result": list(outer.updates)})
                    if method == "answerCallbackQuery":
                        outer.answers.append(body)
                        return self._reply(200, {"ok": True, "result": True})
                    if method == "editMessageText":
                        outer.messages[body["message_id"]] = {"text": body["text"],
                                                              "reply_markup": body.get("reply_markup")}
                        return self._reply(200, {"ok": True, "result": True})
                return self._reply(404, {"ok": False, "description": "no such method"})

            do_GET = do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # --- helpers for tests -----------------------------------------------------------------

    def calls(self, method):
        return [r["json"] for r in self.requests if r["method"] == method]

    def press(self, data, user=4242, chat=4242, message_id=None):
        """Queue a button press. message_id defaults to the newest message."""
        mid = message_id if message_id is not None else self._next_id
        self._uid += 1
        self.updates.append({"update_id": self._uid, "callback_query": {
            "id": f"cb{self._uid}", "from": {"id": user}, "data": data,
            "message": {"message_id": mid, "chat": {"id": chat}}}})

    def text(self, text, user=4242, chat=4242):
        self._uid += 1
        self.updates.append({"update_id": self._uid, "message": {
            "message_id": 1, "from": {"id": user}, "chat": {"id": chat}, "text": text}})

    def buttons(self, message_id=None):
        mid = message_id or self._next_id
        return self.messages[mid]["reply_markup"]["inline_keyboard"][0]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
