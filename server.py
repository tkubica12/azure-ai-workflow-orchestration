"""Tiny authenticated synthetic tools API. No orchestration is hidden here."""

import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from demo import DemoError, TransientSupplierError, OPERATIONS

log = logging.getLogger("tools")


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, body):
        content = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"status": "ready", "data": "fictional"})
        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        expected = "Bearer " + os.environ["DEMO_KEY"]
        if not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
            self.send_json(401, {"error": "Unauthorized"})
            return
        operation = urlparse(self.path).path.removeprefix("/tools/")
        if operation not in OPERATIONS:
            self.send_json(404, {"error": "Unknown operation"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise DemoError("Expected a JSON body smaller than 64 KiB")
            data = json.loads(self.rfile.read(length))
            result = OPERATIONS[operation](data)
        except TransientSupplierError as error:
            log.warning("%s: %s", operation, error)
            self.send_json(503, {"error": str(error)})
        except (DemoError, ValueError, KeyError, TypeError) as error:
            log.warning("%s: %s", operation, error)
            self.send_json(409, {"error": str(error)})
        except Exception:
            log.exception("Activity %s failed", operation)
            self.send_json(503, {"error": "Activity failed; inspect private server log"})
        else:
            self.send_json(200, result)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if len(os.environ.get("DEMO_KEY", "")) < 32:
        raise RuntimeError("Set DEMO_KEY to a random secret of at least 32 characters")
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    threading.Timer(1500, server.shutdown).start()
    server.serve_forever()
    server.server_close()
