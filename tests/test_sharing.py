import io
import json
import struct
import unittest
from http.client import HTTPResponse
from unittest.mock import Mock

import app


def read(route):
    stream = io.BytesIO()
    conn = Mock(makefile=Mock(return_value=io.BytesIO(f"GET {route} HTTP/1.0\r\n\r\n".encode())),
                sendall=stream.write)
    app.H(conn, ("127.0.0.1", 0), None)
    stream.seek(0)
    reply = HTTPResponse(Mock(makefile=Mock(return_value=stream)))
    reply.begin()
    assert reply.status == 200
    return reply.headers["Content-Type"],reply.read()


class SocialTests(unittest.TestCase):
    def test_static_public_image_and_feedback(self):
        html = read("/")[1].decode()
        self.assertIn('name="twitter:card" content="summary_large_image"',html)
        self.assertIn('property="og:image"',html)
        self.assertIn('github.com/Darkernity/tailcheck-agent/issues',html)
        self.assertEqual(html.count('https://longtail.162-35-56-112.sslip.io/static/share.png'),2)
        mime, raw = read("/static/share.png")
        self.assertEqual(mime,"image/png")
        self.assertEqual(raw[:8],b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II",raw[16:24]),(1200,630))
        self.assertEqual(raw,(app.ROOT/"static/share.png").read_bytes())

    def test_discovery(self):
        guide=read("/llms.txt")[1].decode()
        paths=json.loads(read("/api/openapi.json")[1])["paths"]
        for path in ["/api/draft","/api/alerts","/api/watchlist"]:
            self.assertIn(path,paths)
            self.assertIn(path,guide)
