"""A stand-in Datadog Agent that prints the LLM Observability payload.

ddtrace in Agent mode POSTs LLMObs spans to the Agent's EVP proxy. Pointing
DD_TRACE_AGENT_URL here shows the exact JSON Datadog would receive, including
the fields the processor-facing LLMObsSpan object hides (model name, model
provider, token metrics).

Run:  .venv/bin/python lab/fake_intake.py
"""

import gzip
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = 8126


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the transcript clean
        pass

    def do_GET(self):
        print(f"GET  {self.path}", flush=True)
        # ddtrace probes /info to discover which endpoints the Agent supports.
        self._respond(
            {
                "endpoints": ["/v0.4/traces", "/evp_proxy/v2/", "/evp_proxy/v4/"],
                "client_drop_p0s": True,
                "version": "7.99.0-fake",
            }
        )

    def do_POST(self):
        print(f"POST {self.path}", flush=True)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Encoding") == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass

        if "llmobs" in self.path:
            print("\n" + "=" * 72)
            print("POST", self.path)
            print("=" * 72)
            try:
                print(json.dumps(json.loads(raw), indent=2)[:12000])
            except Exception:
                print(raw[:4000])

        self._respond({})

    def _respond(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    print(f"fake intake listening on 127.0.0.1:{PORT}")
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
