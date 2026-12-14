from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlsplit

from tools import browseros_neo


class BrowserOsDiagnosticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entry = {
            "enabled": True,
            "auth_status": "unsupported",
            "transport": {
                "type": "streamable_http",
                "url": "http://127.0.0.1:9010/mcp",
            },
        }

    def test_auth_unsupported_does_not_disable_mcp_registration(self) -> None:
        endpoint, error = browseros_neo._local_http_url(self.entry)

        self.assertIsNone(error)
        self.assertEqual(endpoint.hostname, "127.0.0.1")

    def test_disabled_or_nonlocal_endpoints_are_rejected(self) -> None:
        disabled = {**self.entry, "enabled": False}
        self.assertIn("désactivée", browseros_neo._local_http_url(disabled)[1])

        remote = {
            **self.entry,
            "transport": {"type": "streamable_http", "url": "http://example.test/mcp"},
        }
        self.assertIn("local", browseros_neo._local_http_url(remote)[1])

        credentials = {
            **self.entry,
            "transport": {"type": "streamable_http", "url": "http://user:pass@127.0.0.1/mcp"},
        }
        self.assertIn("local", browseros_neo._local_http_url(credentials)[1])

    def test_large_sse_message_is_not_truncated_at_64_kib(self) -> None:
        message = {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"tools": [{"name": "tabs", "description": "x" * (70 * 1024)}]},
        }
        body = f"event: message\ndata: {json.dumps(message)}\n\n".encode()

        decoded = browseros_neo._decode_mcp_messages(body, "text/event-stream; charset=utf-8")

        self.assertEqual(decoded[0]["id"], 2)
        self.assertEqual(decoded[0]["result"]["tools"][0]["name"], "tabs")

    def test_oversized_sse_message_is_rejected(self) -> None:
        body = b"data: " + b"x" * (browseros_neo.MCP_RESPONSE_LIMIT_BYTES + 1)

        with self.assertRaises(browseros_neo.BrowserOsDiagnosticError):
            browseros_neo._decode_mcp_messages(body, "text/event-stream")

    def test_mcp_probe_negotiates_session_and_lists_tools(self) -> None:
        expected = sorted(browseros_neo.REQUIRED_BROWSEROS_TOOLS)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def _respond(self, status: int, payload: dict[str, object] | None = None) -> None:
                body = json.dumps(payload).encode() if payload is not None else b""
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                method = request.get("method")
                if method == "initialize":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Mcp-Session-Id", "test-session")
                    body = json.dumps(
                        {"jsonrpc": "2.0", "id": request["id"], "result": {"protocolVersion": "2025-03-26"}}
                    ).encode()
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif method == "notifications/initialized":
                    self._respond(202)
                elif method == "tools/list":
                    tools = [{"name": name} for name in expected]
                    self._respond(
                        200,
                        {"jsonrpc": "2.0", "id": request["id"], "result": {"tools": tools}},
                    )
                else:
                    self._respond(400)

            def do_DELETE(self) -> None:
                self._respond(200)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = urlsplit(f"http://127.0.0.1:{server.server_port}/mcp")
            names = browseros_neo._probe_mcp_tools(endpoint)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(names, set(expected))

    def test_wait_retries_cold_start_until_required_tools_are_ready(self) -> None:
        expected = set(browseros_neo.REQUIRED_BROWSEROS_TOOLS)
        endpoint = urlsplit("http://127.0.0.1:9010/mcp")
        with (
            mock.patch.object(browseros_neo, "_read_codex_mcp_entry", return_value=(self.entry, None)),
            mock.patch.object(browseros_neo, "_local_http_url", return_value=(endpoint, None)),
            mock.patch.object(
                browseros_neo,
                "_probe_mcp_tools",
                side_effect=[browseros_neo.BrowserOsDiagnosticError("not ready"), expected],
            ) as probe,
            mock.patch.object(browseros_neo.time, "sleep"),
        ):
            names, error = browseros_neo._wait_for_browseros_mcp(1)

        self.assertIsNone(error)
        self.assertEqual(names, expected)
        self.assertEqual(probe.call_count, 2)

    def test_wait_times_out_when_endpoint_never_starts(self) -> None:
        endpoint = urlsplit("http://127.0.0.1:9010/mcp")
        with (
            mock.patch.object(browseros_neo, "_read_codex_mcp_entry", return_value=(self.entry, None)),
            mock.patch.object(browseros_neo, "_local_http_url", return_value=(endpoint, None)),
            mock.patch.object(
                browseros_neo,
                "_probe_mcp_tools",
                side_effect=browseros_neo.BrowserOsDiagnosticError("endpoint unavailable"),
            ),
        ):
            names, error = browseros_neo._wait_for_browseros_mcp(0)

        self.assertIsNone(names)
        self.assertEqual(error, "endpoint unavailable")

    def test_wait_rejects_a_catalog_missing_required_tools(self) -> None:
        endpoint = urlsplit("http://127.0.0.1:9010/mcp")
        with (
            mock.patch.object(browseros_neo, "_read_codex_mcp_entry", return_value=(self.entry, None)),
            mock.patch.object(browseros_neo, "_local_http_url", return_value=(endpoint, None)),
            mock.patch.object(browseros_neo, "_probe_mcp_tools", return_value={"tabs"}),
        ):
            names, error = browseros_neo._wait_for_browseros_mcp(0)

        self.assertIsNone(names)
        self.assertIn("Outils BrowserOS requis absents", error)


if __name__ == "__main__":
    unittest.main()
