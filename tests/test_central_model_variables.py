"""Exercise the trusted Central-variable reader against a local GitHub API fixture."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/opencode-ai-task/read-central-model-variables.py"


class CentralVariableReaderTests(unittest.TestCase):
    def run_reader(self, server, output, app_id="42", private_key="fixture"):
        env = {
            **os.environ,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}",
            "APP_ID": app_id,
            "APP_PRIVATE_KEY": private_key,
        }
        return subprocess.run(["python3", str(SCRIPT)], env=env, capture_output=True, text=True)

    def test_mints_read_only_token_reads_values_and_treats_only_404_as_unset(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                calls.append(("GET", self.path, self.headers.get("Authorization")))
                if self.path == "/repos/r0w4n/central-ai-workflow/installation":
                    self.respond(200, {"id": 123})
                elif self.path.endswith("/CENTRAL_AI_MODEL"):
                    self.respond(200, {"value": "opencode-go/beam-contributor"})
                elif self.path.endswith("/CENTRAL_AI_ESCALATION_MODEL"):
                    self.respond(404, {"message": "Not Found"})
                elif self.path.endswith("/CENTRAL_AI_REVIEW_MODEL"):
                    self.respond(200, {"value": "opencode-go/muse-ember-1.1-free"})
                else:
                    self.respond(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append(("POST", self.path, body))
                self.respond(201, {
                    "token": "narrow-token",
                    "permissions": {"actions_variables": "read", "metadata": "read"},
                })

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                key = Path(directory) / "key.pem"
                subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                                "rsa_keygen_bits:2048", "-out", str(key)],
                               check=True, capture_output=True)
                output = Path(directory) / "outputs"
                result = self.run_reader(server, output, private_key=key.read_text())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.read_text().splitlines(), [
                    "central_model=opencode-go/beam-contributor",
                    "central_review_model=opencode-go/muse-ember-1.1-free",
                    "central_escalation_model=",
                    "central_models_status=available",
                    "central_models_warning=",
                ])
                post = next(call for call in calls if call[0] == "POST")
                self.assertEqual(post[2], {
                    "repositories": ["central-ai-workflow"],
                    "permissions": {"actions_variables": "read"},
                })
                self.assertEqual(calls[-1][2], "Bearer narrow-token")
        finally:
            server.shutdown()
            server.server_close()

    def test_optional_app_credentials_fall_back_without_api_calls(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_error(500)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "outputs"
                result = self.run_reader(server, output, app_id="", private_key="")
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = output.read_text().splitlines()
                self.assertEqual(lines[:3], [
                    "central_model=", "central_review_model=", "central_escalation_model=",
                ])
                self.assertIn("central_models_status=unavailable", lines)
                warning = next(line for line in lines if line.startswith("central_models_warning="))
                self.assertIn("APP_ID", warning)
                self.assertIn("APP_PRIVATE_KEY", warning)
                self.assertIn("CENTRAL_AI_REVIEW_MODEL", warning)
                self.assertIn("no GitHub App credentials were supplied", result.stderr)
        finally:
            server.shutdown()
            server.server_close()

    def test_permission_failure_is_not_treated_as_unset(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.endswith("/installation"):
                    body = b'{"id":123}'
                    self.send_response(200)
                else:
                    body = b'{"message":"Resource not accessible by integration"}'
                    self.send_response(403)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = b'{"token":"narrow-token","permissions":{"actions_variables":"read"}}'
                self.send_response(201)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                key = Path(directory) / "key.pem"
                subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                                "rsa_keygen_bits:2048", "-out", str(key)],
                               check=True, capture_output=True)
                output = Path(directory) / "outputs"
                result = self.run_reader(server, output, private_key=key.read_text())
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("403", result.stderr)
                self.assertFalse(output.exists())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
