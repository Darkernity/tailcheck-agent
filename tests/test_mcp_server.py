import json
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mcp_server as mcp


def request(method, params):
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}


class MCPTests(unittest.TestCase):
    def test_stdio_initialize_notification_ping_and_tools_list(self):
        initialization = {"protocolVersion": "2024-11-05", "capabilities": {},
                          "clientInfo": {"name": "offline-test", "version": "1"}}
        messages = [request("initialize", initialization),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {**request("ping", {}), "id": "ping"}, {**request("tools/list", {}), "id": 9}]
        child = subprocess.run([sys.executable, "-B", str(ROOT / "mcp_server.py")],
                               input="".join(json.dumps(m) + "\n" for m in messages),
                               text=True, capture_output=True, check=True, env={}, timeout=5)
        self.assertEqual(child.stderr, "")
        replies = [json.loads(line) for line in child.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [7, "ping", 9])
        self.assertTrue(all(r["jsonrpc"] == "2.0" for r in replies))
        init, ping, listed = [r["result"] for r in replies]
        self.assertEqual(init["protocolVersion"], "2024-11-05")
        self.assertEqual(init["capabilities"], {"tools": {}})
        self.assertEqual(ping, {})
        self.assertEqual({t["name"]: t["inputSchema"]["required"] for t in listed["tools"]},
                         {"tailcheck_verdict": ["q"], "tailcheck_wallet": ["address"], "tailcheck_health": []})
        for tool in listed["tools"]:
            for phrase in ("read-only", "deterministic", "insufficient_evidence"):
                self.assertIn(phrase, tool["description"].lower())

    def test_all_tools_forward_the_correct_path_and_json(self):
        cases = (("tailcheck_verdict", {"q": "A & B"}, "/api/verdict?q=A+%26+B"),
                 ("tailcheck_wallet", {"address": "11111111111111111111111111111111"},
                  "/api/wallet?address=11111111111111111111111111111111"),
                 ("tailcheck_health", {}, "/api/health"))
        for name, arguments, path in cases:
            with self.subTest(tool=name), patch.object(mcp.urllib.request, "urlopen") as urlopen:
                body = b'{"mocked": true}'
                response = BytesIO(body)
                response.status = 200
                urlopen.return_value = response
                env = {} if name == "tailcheck_health" else {"TAILCHECK_API_BASE": "http://127.0.0.1:8403/"}
                with patch.object(mcp, "os", SimpleNamespace(environ=env)):
                    reply = mcp.handle_request(request("tools/call", {"name": name, "arguments": arguments}))
                self.assertEqual(reply["result"], {"content": [{"type": "text", "text": body.decode()}], "isError": False})
                base = env.get("TAILCHECK_API_BASE", "https://longtail.162-35-56-112.sslip.io")
                self.assertEqual(urlopen.call_args.args[0].full_url, base.rstrip("/") + path)
                self.assertEqual(urlopen.call_args.args[0].get_method(), "GET")
                self.assertEqual(urlopen.call_args.kwargs["timeout"], 60)

    def test_http_failure_keeps_status_and_body(self):
        body = b'{"error":"ambiguous ticker","candidates":[]}'
        with patch.object(mcp.urllib.request, "urlopen", side_effect=HTTPError(
                "https://tailcheck.invalid/api/verdict", 409, "Conflict", {}, BytesIO(body))):
            reply = mcp.handle_request(request("tools/call", {"name": "tailcheck_verdict", "arguments": {"q": "A"}}))
        self.assertEqual(reply["result"], {"isError": True,
                                          "content": [{"type": "text", "text": "HTTP 409\n" + body.decode()}]})

    def test_non_json_upstream_is_a_tool_error(self):
        response = BytesIO(b"maintenance page")
        response.status = 200
        with patch.object(mcp.urllib.request, "urlopen", return_value=response):
            reply = mcp.handle_request(request("tools/call", {"name": "tailcheck_health"}))
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("HTTP 200 returned invalid JSON", reply["result"]["content"][0]["text"])

    def test_invalid_messages_return_json_rpc_errors(self):
        self.assertEqual(mcp.handle_line(b"{")["error"]["code"], -32700)
        self.assertEqual(mcp.handle_line(b"null")["error"]["code"], -32600)
        cases = (("missing_method", {}, -32601),
                 ("initialize", {"protocolVersion": 42}, -32602),
                 ("ping", [], -32602),
                 ("tools/call", {"name": "missing_tool"}, -32602),
                 ("tools/call", {"name": "tailcheck_wallet"}, -32602),
                 ("tools/call", {"name": "tailcheck_wallet", "arguments": {"address": 42}}, -32602),
                 ("tools/call", {"name": "tailcheck_health", "arguments": {"extra": True}}, -32602))
        with patch.object(mcp.urllib.request, "urlopen") as urlopen:
            for method, params, code in cases:
                with self.subTest(method=method, params=params):
                    reply = mcp.handle_request(request(method, params))
                    self.assertEqual(reply["error"]["code"], code)
                    self.assertEqual(reply["id"], 7)
            urlopen.assert_not_called()
