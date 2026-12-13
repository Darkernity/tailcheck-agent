import unittest
from unittest.mock import patch
from app import offline_demo

class DemoTest(unittest.TestCase):
    def test_fixture_preserves_missing_omitted_and_zero_without_client(self):
        with patch("app.Client", side_effect=AssertionError("unexpected live request")):
            data=offline_demo()
        self.assertEqual(data["pools"][0]["price_change_percentage"], {"m5":None,"h24":0})
        self.assertEqual(data["tools_called"], [])
        self.assertTrue(data["demo"])

    def test_http_demo_requires_no_live_client(self):
        from io import BytesIO
        import json
        from http.client import HTTPResponse
        from unittest.mock import Mock
        from app import H
        connection=Mock()
        connection.makefile.return_value=BytesIO(b"GET /api/demo HTTP/1.0\r\n\r\n")
        output=BytesIO()
        connection.sendall.side_effect=output.write
        with patch("app.Client",side_effect=AssertionError("network forbidden")):
            H(connection,("127.0.0.1",12345),None)
        output.seek(0)
        client=Mock()
        client.makefile.return_value=output
        response=HTTPResponse(client)
        response.begin()
        self.assertEqual(response.status,200)
        self.assertEqual(response.headers["Content-Type"],"application/json; charset=utf-8")
        self.assertEqual(json.loads(response.read()),offline_demo())
