"""Exercise the trusted provider launcher without live account credentials."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts/opencode-ai-task"


class ProviderTests(unittest.TestCase):
    def launch(self, model, keys=None, config=None):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "opencode"
            binary.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                              "print(json.dumps({'keys': {k: v for k, v in os.environ.items() "
                              "if k.endswith('API_KEY')}, 'config': json.loads(os.environ.get("
                              "'OPENCODE_CONFIG_CONTENT', '{}')), 'args': sys.argv[1:]}))\n")
            binary.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if not k.endswith("API_KEY")}
            env["PATH"] = directory + os.pathsep + env["PATH"]
            env.update(keys or {})
            if config is not None:
                env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            return subprocess.run(["bash", str(SCRIPTS / "provider-auth.sh"), model,
                                   "run", "--model", model, "test prompt"],
                                  env=env, capture_output=True, text=True)

    def test_preset_request_configuration_preserves_permissions_and_model_reference(self):
        reference = "openrouter/@preset/central#high"
        keys = {"OPENROUTER_API_KEY": "router-test", "OPENCODE_API_KEY": "go-test",
                "OPENAI_API_KEY": "openai-test"}
        config = {"permissions": [{"action": "*", "effect": "deny"}], "update": "disable"}
        result = self.launch(reference, keys, config)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["keys"], {"OPENROUTER_API_KEY": "router-test"})
        self.assertEqual(value["args"], ["run", "--model", reference, "test prompt"])
        self.assertEqual(value["config"]["permissions"], config["permissions"])
        model = value["config"]["providers"]["openrouter"]["models"]["@preset/central"]
        self.assertNotIn("modelID", model)
        self.assertEqual(model["variants"], [{"id": "high", "body": {"reasoning": {"effort": "high"}}}])
        self.assertNotIn("models", model.get("body", {}))

    def test_preset_does_not_require_go_or_openai_key(self):
        result = self.launch("openrouter/@preset/central", {"OPENROUTER_API_KEY": "router-test"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("@preset/central", result.stdout)

    def test_direct_openrouter_model_does_not_receive_central_preset_config(self):
        keys = {"OPENROUTER_API_KEY": "router-test", "OPENCODE_API_KEY": "go-test",
                "OPENAI_API_KEY": "openai-test"}
        config = {"permissions": [{"action": "*", "effect": "deny"}],
                  "providers": {"openrouter": {"models": {"@preset/central": {"modelID": "preset"}}}}}
        result = self.launch("openrouter/anthropic/claude-sonnet-4", keys, config)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["keys"], {"OPENROUTER_API_KEY": "router-test"})
        self.assertEqual(value["config"], config)
        self.assertEqual(value["args"][:3], ["run", "--model", "openrouter/anthropic/claude-sonnet-4"])

    def test_missing_selected_credential_fails_without_running_agent(self):
        for model, name in [("openrouter/@preset/central", "OPENROUTER_API_KEY"),
                            ("opencode-go/glm-5.3", "OPENCODE_GO_API_KEY"),
                            ("openai/gpt-5.3-codex", "OPENAI_API_KEY")]:
            with self.subTest(model=model):
                result = self.launch(model)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn(name, result.stderr)

    def test_explicit_overrides_only_receive_their_own_credential(self):
        keys = {"OPENROUTER_API_KEY": "router-test", "OPENCODE_API_KEY": "go-test",
                "OPENAI_API_KEY": "openai-test"}
        for model, name in [("opencode-go/glm-5.3#high", "OPENCODE_API_KEY"),
                            ("openai/gpt-5.3-codex#high", "OPENAI_API_KEY")]:
            result = self.launch(model, keys)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["keys"], {name: keys[name]})

    def test_unapproved_preset_and_invalid_json_fail_closed(self):
        result = self.launch("openrouter/@preset/unapproved", {"OPENROUTER_API_KEY": "test"})
        self.assertNotEqual(result.returncode, 0)
        result = subprocess.run(["python3", str(SCRIPTS / "provider-config.py")],
                                input="broken json", text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_router_secret_redaction_is_literal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.txt"
            secret = "sk-or-test.[literal]+value"
            path.write_text(secret + "\n" + secret)
            result = subprocess.run(["bash", str(SCRIPTS / "redact.sh"), directory],
                                    env={**os.environ, "OPENROUTER_API_KEY": secret},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(secret, path.read_text())
            self.assertEqual(path.read_text().count("[REDACTED-OPENROUTER-KEY]"), 2)

    @unittest.skipUnless(os.environ.get("OPENCODE_TEST_BIN"), "optional pinned-CLI transport check")
    def test_pinned_cli_sends_preset_for_tools_continuations_and_auxiliary_requests(self):
        requests = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "evidence.txt").write_text("fixture evidence")

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    requests.append(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    has_tool_result = any(row["role"] == "tool" for row in body["messages"])
                    use_tool = bool(body.get("tools")) and not has_tool_result
                    delta = {"role": "assistant", "content": "OK"}
                    if use_tool:
                        delta = {"role": "assistant", "tool_calls": [{
                            "index": 0, "id": "read-1", "type": "function", "function": {
                                "name": "read", "arguments": json.dumps({"path": str(root / "evidence.txt")})}}]}
                    for change, reason in [(delta, None), ({}, "tool_calls" if use_tool else "stop")]:
                        chunk = {"id": "fixture-1", "object": "chat.completion.chunk", "created": 1,
                                 "model": "fixture-routed-model", "choices": [{"index": 0,
                                 "delta": change, "finish_reason": reason}]}
                        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                    self.wfile.write(b"data: [DONE]\n\n")

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # A local transport fixture only; no OpenRouter account is contacted.
                config = {"providers": {"openrouter": {"settings": {
                    "baseURL": f"http://127.0.0.1:{server.server_port}/api/v1"}}}, "update": "disable"}
                bin_dir = root / "bin"
                bin_dir.mkdir()
                (bin_dir / "opencode").symlink_to(os.environ["OPENCODE_TEST_BIN"])
                env = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "HOME": directory,
                       "OPENCODE_CONFIG_CONTENT": json.dumps(config), "OPENROUTER_API_KEY": "fixture-key",
                       "OPENCODE_DISABLE_PROJECT_CONFIG": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true"}
                result = subprocess.run(["bash", str(SCRIPTS / "provider-auth.sh"),
                                         "openrouter/@preset/central#high", "run", "--standalone",
                                         "--archived", "--auto", "--format", "json", "--model",
                                         "openrouter/@preset/central#high", "Read evidence.txt and reply OK"],
                                        env=env, cwd=directory, capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(requests)
                self.assertTrue(all(row["model"] == "@preset/central" for row in requests))
                self.assertTrue(all(row.get("reasoning") == {"effort": "high"} for row in requests))
                self.assertTrue(any(row.get("tools") for row in requests))
                self.assertTrue(any(any(message["role"] == "tool" for message in row["messages"])
                                    for row in requests), result.stdout)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
