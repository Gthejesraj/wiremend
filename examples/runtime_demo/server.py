from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class DemoHandler(BaseHTTPRequestHandler):
    mode = "old"

    def do_POST(self) -> None:
        if self.path != "/v1/messages":
            self._send(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if (
            self.mode == "new"
            and body.get("model") == "next-gen-model"
            and "temperature" in body
        ):
            self._send(
                400,
                {
                    "error": {
                        "type": "invalid_request",
                        "message": "temperature is not supported for model next-gen-model",
                    }
                },
            )
            return
        self._send(200, {"id": "msg_demo", "status": "accepted"})

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, payload: dict[str, object]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["old", "new"], required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()

    DemoHandler.mode = args.mode
    server = ThreadingHTTPServer((args.host, args.port), DemoHandler)
    print(f"runtime demo server {args.mode} http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
