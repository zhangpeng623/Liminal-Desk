"""Local loopback HTTP tool server for one O5 session.

Only the local vendor process gets a per-session route. Tool names are
supplied by the caller (desk/chat.py) before a session starts.
"""
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(2)
        route = self.server
        name = self.path.removeprefix(route.prefix)
        if not self.path.startswith(route.prefix) or name not in TOOLS:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 2048:
                raise ValueError()
            data = {} if size == 0 and name == "desk_read" else json.loads(self.rfile.read(size))
        except (ValueError, OSError, RecursionError):
            self.send_error(400)
            return
        with route.gate:
            if not route.active:
                self.send_error(410)
                return
            reply = route.job.invoke(name, data)
        raw = json.dumps(reply, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ToolServer(ThreadingHTTPServer):
    def __init__(self, job):
        super().__init__(("127.0.0.1", 0), Handler)
        self.job, self.active = job, True
        self.gate = threading.Lock()
        self.prefix = "/" + secrets.token_hex(16) + "/"
        threading.Thread(target=self.serve_forever, args=(.05,), daemon=True).start()

    def definitions(self):
        for name, description in TOOLS.items():
            yield dict(name=name, description=description,
                       url=f"http://127.0.0.1:{self.server_port}{self.prefix}{name}",
                       parameters=dict(type="object", properties={},
                                       required=[], additionalProperties=False),
                       timeoutSeconds=3, maxResultChars=800)

    def close(self):
        with self.gate:
            self.active = False
        self.shutdown()
        self.server_close()
