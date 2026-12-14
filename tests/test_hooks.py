"""No public network. The default receiver uses anonymous pipes and the standard HTTP request parser."""
from collections import deque
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch

from test_watch_api import http
from test_wallet import BONK
from patrol_demo import report,START
import alerts
import app
import hooks
import patrol
from watchlist import Store, WatchError, iso

TEST_TCP=os.getenv("TAILCHECK_TEST_LOOPBACK")=="1"
DEST="https://relay.example.com/alerts"
ORIGIN="https://service.example.com"
TOKEN="ab"*32
HEADERS={"Host":ORIGIN[8:],"Origin":ORIGIN}
SUB={"action":"subscribe","token":TOKEN,"url":DEST}


def answers(*ips):
    return [(socket.AF_INET6 if ":" in i else socket.AF_INET,socket.SOCK_STREAM,6,"",
             (i,443,0,0) if ":" in i else (i,443)) for i in ips]


class PipeStream:
    """HTTPConnection and BaseHTTPRequestHandler over local full-duplex stdio."""
    def __init__(self, reader, writer):
        self.reader = os.fdopen(reader, "rb")
        self.writer = os.fdopen(writer, "wb", buffering=0)
    def makefile(self,*args):
        return self.reader
    def sendall(self, data):
        self.writer.write(data)
    def close(self):
        self.writer.close()


class Receiver:
    def __init__(self, tcp=False, status=204, size=0):
        self.events=[]
        self.tcp=tcp
        receiver=self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                body=self.rfile.read(int(self.headers["Content-Length"]))
                receiver.events.append((self.path,self.headers,body))
                self.send_response(status)
                self.send_header("Content-Length",str(size))
                self.end_headers()
                self.wfile.write(b"x"*size)
        self.handler=Handler

    def __call__(self,url,body,headers):
        if url!=DEST:
            raise ValueError()
        if self.tcp:
            server=TCPServer(("127.0.0.1",0),self.handler)
            server.timeout=3
            conn=HTTPConnection(*server.server_address,timeout=3)
            # Never let the public-address DNS test double resolve the loopback receiver.
            conn.auto_open=0
            serve=server.handle_request
        else:
            src,tx=os.pipe()
            dest,rx=os.pipe()
            client,server=PipeStream(dest,tx),PipeStream(src,rx)
            conn=HTTPConnection("relay.example.com",timeout=3)
            conn.sock=client
            conn.auto_open=0
            def serve():
                try:
                    self.handler(server,("local",0),None)
                finally:
                    server.close()
        thread=threading.Thread(target=serve,daemon=True)
        thread.start()
        try:
            if self.tcp:
                conn.sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
                conn.sock.settimeout(3)
                conn.sock.connect(server.server_address)
                if conn.sock.getpeername()!=server.server_address:
                    raise AssertionError("Unexpected test peer")
            return hooks.exchange(conn,"/alerts",body,headers)
        finally:
            conn.close()
            thread.join(4)
            if self.tcp:
                server.server_close()
            else:
                client.reader.close()
                server.reader.close()


class HookTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for c in [patch.dict(os.environ,{"TAILCHECK_DB":str(Path(temp.name)/"watch.sqlite3"),
                                       "TAILCHECK_WEBHOOK_URLS":DEST},clear=True),
                  patch.object(alerts,"PUBLIC_URL",ORIGIN),patch.object(app,"HOOK_HITS",deque()),
                  patch.object(socket,"getaddrinfo",return_value=answers("8.8.8.8"))]:
            c.start()
            self.addCleanup(c.stop)

    def post(self,body=SUB,headers=HEADERS):
        return http("POST","/api/webhooks",body,headers=headers)

    def status(self):
        return self.post({"action":"status","token":TOKEN})[1]

    def failure(self):
        store=Store()
        run=store.start(777,"2099-01-01T00:00:00Z",False)
        store.save(run,BONK,"2099-01-01T00:00:01Z",*patrol.failure("Test only"))
        store.finish(run,"2099-01-01T00:01:00Z")

    def test_risky_url_rejection_even_if_misconfigured(self):
        for url in ("http://relay.example.com/alerts","https://127.0.0.1/","https://[::1]/",
                    "https://user@relay.example.com/a","https://relay.example.com:8080/",
                    "https://relay.example.com/a?b","https://relay.example.com/a#b",
                    "https://relay.example.com/../foo","https://localhost/","https://a.localhost/",
                    "https://relay.example.com/%0d","https://relay.example.com\\@local/"):
            with self.subTest(url=url),patch.dict(os.environ,TAILCHECK_WEBHOOK_URLS=url):
                with self.assertRaises(ValueError):
                    hooks.target(url)
        with self.assertRaises(ValueError):
            hooks.target(DEST+"/unapproved")

    def test_any_unsafe_dns_answer_rejects_all(self):
        for bad in ("127.0.0.1","0.0.0.0","10.0.0.1","172.16.0.1","192.168.0.1","169.254.169.254",
                    "100.64.1.1","192.88.99.1","168.63.129.16","224.1.2.3","::","::1","::ffff:8.8.8.8",
                    "fe80::1","fc00::1","2002:7f00:1::","64:ff9b::7f00:1","ff02::1","2001:db8::3"):
            with self.subTest(ip=bad), self.assertRaises(ValueError):
                hooks.target(DEST,lambda *_:answers("8.8.8.8",bad))

    def test_delivery_revalidates_and_pins_numeric_ip_with_sni(self):
        with patch.object(socket,"socket") as sock,patch("hooks.ssl.create_default_context") as tls, \
                patch("hooks.exchange",return_value=202):
            self.assertEqual(hooks.deliver(DEST,b"{}",{}),202)
            sock.return_value.__enter__.return_value.connect.assert_called_once_with(("8.8.8.8",443))
            self.assertEqual(tls.return_value.wrap_socket.call_args.kwargs["server_hostname"],"relay.example.com")
            socket.getaddrinfo.return_value=answers("127.0.0.1")
            with self.assertRaises(ValueError):
                hooks.deliver(DEST,b"{}",{})
            sock.assert_called_once()

    def test_origin_enable_and_rate_limits(self):
        with patch.dict(os.environ,TAILCHECK_WEBHOOK_URLS=""):
            self.assertEqual(self.post()[0],404)
        for bad in ({},{"Origin":"https://wrong.invalid"},{**HEADERS,"Sec-Fetch-Site":"cross-site"}):
            self.assertEqual(self.post(headers=bad)[0],403)
        for _ in range(5):
            self.assertEqual(self.status()["state"],"absent")
        self.assertEqual(self.post()[0],429)

    def test_limit_repeat_readback_and_unsubscribe(self):
        with patch.dict(os.environ,TAILCHECK_WEBHOOK_URLS=",".join(DEST+str(i) for i in range(4))):
            for i in range(4):
                self.assertEqual(self.post({**SUB,"url":DEST+str(i),"token":str(i)*64})[0],201 if i<3 else 409)
            self.assertEqual(self.post({**SUB,"url":DEST+"1","token":"0"*64})[0],409)

    def test_live_worker_local_signed_http_and_no_repeat(self):
        if TEST_TCP:
            # Surface a denied bind explicitly, before the worker handles delivery failures.
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1",0))
        one=self.post()
        self.assertEqual(one[0],201)
        self.assertNotIn("secret",self.post()[1])
        Store().edit(BONK)
        recv=Receiver(tcp=TEST_TCP)
        with patch.object(hooks,"deliver",recv):
            first=patrol.run_once()
            again=patrol.run_once()
        self.assertEqual(first["status"],"error")
        self.assertTrue(again["reused"])
        self.assertEqual(len(recv.events),1)
        path,headers,body=recv.events[0]
        event=http(path="/api/alerts")[1]["items"][0]
        self.assertEqual(json.loads(body),event)
        self.assertEqual(headers["X-TailCheck-ID"],event["id"])
        msg=headers["X-TailCheck-Timestamp"].encode()+b"."+body
        sig=hmac.new(bytes.fromhex(one[1]["secret"]),msg,hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-TailCheck-Signature"],"sha256="+sig)
        self.assertEqual(self.status()["recent"][0]["outcome"],"delivered")
        self.assertNotIn(one[1]["secret"],str(self.status()))
        self.assertEqual(self.post({"action":"unsubscribe","token":TOKEN})[1]["state"],"absent")
        self.assertEqual(self.status()["state"],"absent")

    def test_no_redirect_no_immediate_retry_and_disable(self):
        self.post()
        self.failure()
        recv=Receiver(status=302)
        for t in (1000,1001,1400,1900,2500):
            hooks.Hooks(Store()).drain(recv,lambda:t)
        self.assertEqual(len(recv.events),3)
        status=self.status()
        self.assertEqual(status["state"],"disabled")
        self.assertEqual(status["recent"][0]["first_error"],"http_302")
        self.assertEqual(status["recent"][0]["attempts"],3)

    def test_committed_change_after_subscription_only(self):
        store = Store()
        store.edit(BONK)
        # Disposable fixture, including one older change in the same feed.
        base = datetime(2099,1,1,tzinfo=timezone.utc)
        for i,notice in enumerate([None,"first","second"]):
            at = base + timedelta(minutes=30*i)
            if i==2:
                with patch.object(hooks,"datetime") as date:
                    date.now.return_value = at - timedelta(seconds=1)
                    self.assertEqual(self.post()[0],201)
            run = store.start(int(at.timestamp()),iso(at),False)
            row = patrol.observation(BONK, report(BONK,at,notice=notice),store.previous(BONK))
            store.save(run,BONK,iso(at),*row)
            store.finish(run,iso(at))
        feed = http(path="/api/alerts?limit=1")[1]
        self.assertEqual(feed["total"],2)
        self.assertEqual(feed["items"][0]["status"],"change")
        receiver = Receiver()
        for _ in range(2):
            hooks.Hooks(Store()).drain(receiver)
        self.assertEqual(len(receiver.events),1)
        self.assertEqual(json.loads(receiver.events[0][2]),feed["items"][0])
        self.assertEqual(self.status()["recent"][0]["outcome"],"delivered")

    def test_oversize_and_timeout_are_unconfirmed(self):
        self.post()
        self.failure()
        for t,recv in ((10,Receiver(status=200,size=4097)),(410,Mock(side_effect=TimeoutError))):
            hooks.Hooks(Store()).drain(recv,lambda:t)
        self.assertEqual(self.status()["recent"][0]["outcome"],"retry")
        self.assertEqual(self.status()["recent"][0]["first_error"],"unconfirmed")

    def test_unsubscribe_and_late_ack_do_not_resurrect(self):
        self.post()
        self.failure()
        def send(*args):
            self.post({"action":"unsubscribe","token":TOKEN})
            return 204
        hooks.Hooks(Store()).drain(send)
        self.assertEqual(self.status(),{"state":"absent"})

    def test_synthetic_never_queues(self):
        self.post()
        Store().edit(BONK)
        with patch.object(hooks,"deliver") as send:
            patrol.run_once(now=lambda:START,fetch=lambda m:report(m))
            hooks.Hooks(Store()).drain()
            send.assert_not_called()
        self.assertEqual(self.status()["recent"],[])
