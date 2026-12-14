"""Optional signed notifications for operator-approved public HTTPS receivers."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import threading
import time
from urllib.parse import urlsplit

import alerts
from outbound import bounded_call
from watchlist import WatchError

SLOTS = threading.BoundedSemaphore(3)
TIMEOUT = 4
MAX_RESPONSE = 4096
MAX_SUBS = 3
MAX_BATCH = 12
# Strict DNS names only. Restrict paths to plain ASCII, no userinfo, ports, query or fragments.
DESTINATION = re.compile(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}/[A-Za-z0-9_./-]{0,180}")
REJECT = tuple(map(ipaddress.ip_network,(
    "192.0.0.0/24","192.88.99.0/24","168.63.129.16/32",
    "2001::/23","2002::/16","3fff::/20",
)))
UNICAST = ipaddress.ip_network("2000::/3")


def allowed():
    return {v for v in os.getenv("TAILCHECK_WEBHOOK_URLS","").split(",")
            if DESTINATION.fullmatch(v) and len(v)<=340 and ".." not in v}


def target(url, resolve=None):
    if not isinstance(url,str) or url not in allowed():
        raise ValueError()
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host or len(host)>253 or host.endswith((".local",".localhost",".internal",".home",".arpa")):
        raise ValueError()
    results = (resolve or socket.getaddrinfo)(host,443,socket.AF_UNSPEC,socket.SOCK_STREAM, socket.IPPROTO_TCP)
    if not results:
        raise ValueError()
    for family, _, _, _, sockaddr in results:
        address = ipaddress.ip_address(sockaddr[0])
        if (family not in (socket.AF_INET,socket.AF_INET6) or sockaddr[1]!=443 or "%" in sockaddr[0]
                or not address.is_global or address.is_multicast or address.is_reserved
                or address.is_loopback or address.is_link_local or address.is_unspecified
                or address.version==6 and (address not in UNICAST or sockaddr[3]!=0)
                or any(address in subnet for subnet in REJECT)):
            raise ValueError()
    family, _, _, _, sockaddr = results[0]
    return host, parsed.path, family, sockaddr


def deliver(url, body, headers):
    # Resolve again on EVERY attempt. Connect to the numeric sockaddr, never re-resolve.
    host, path, family, address = target(url)
    conn = http.client.HTTPSConnection(host,timeout=TIMEOUT)
    conn.auto_open = 0
    try:
        with socket.socket(family,socket.SOCK_STREAM) as sock:
            sock.settimeout(TIMEOUT)
            sock.connect(address)
            conn.sock = ssl.create_default_context().wrap_socket(sock,server_hostname=host)
            return exchange(conn,path,body,headers)
    finally:
        conn.close()


def exchange(conn,path,body,headers):
    conn.request("POST",path,body,headers)
    with conn.getresponse() as response:
        if len(response.read(MAX_RESPONSE+1))>MAX_RESPONSE:
            raise ValueError()
        return response.status  # no redirect handling or response body storage


SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions(
 token TEXT PRIMARY KEY, url TEXT UNIQUE NOT NULL, secret TEXT, since TEXT NOT NULL,
 state TEXT NOT NULL, failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS deliveries(
 token TEXT REFERENCES subscriptions(token) ON DELETE CASCADE,
 event TEXT NOT NULL, payload BLOB NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 due INTEGER NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT 'queued',
 first_error TEXT, updated INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(token, event)
);
"""


class Hooks:
    def __init__(self, store):
        self.store = store
        self.path = store.path.with_name(store.path.name+".hooks.sqlite3")
        if not self.path.exists():
            self.path.touch(mode=0o600,exist_ok=True)
        with self.db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path,timeout=2)) as db, db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def manage(self, data):
        action, token = data.get("action"), data.get("token")
        if (action not in ("subscribe","status","unsubscribe") or not isinstance(token,str)
                or not re.fullmatch("[0-9a-f]{64}",token)
                or set(data) != ({"action","token","url"} if action=="subscribe" else {"action","token"})):
            raise ValueError()
        key = hashlib.sha256(token.encode()).hexdigest()
        if action=="subscribe":
            try:
                bounded_call(SLOTS, TIMEOUT, lambda: target(data["url"]))
            except Exception:
                raise WatchError(400,"Receiver not approved or public DNS unavailable.") from None
        with self.db() as db:
            row = db.execute("SELECT * FROM subscriptions WHERE token=?",(key,)).fetchone()
            if action=="unsubscribe":
                db.execute("DELETE FROM subscriptions WHERE token=?",(key,))
                return 200, {"state":"absent"}
            if action=="subscribe":
                if row and row["url"]!=data["url"]:
                    raise WatchError(409,"Management token already in use.")
                if not row:
                    if db.execute("SELECT count(*) FROM subscriptions").fetchone()[0]>=MAX_SUBS:
                        raise WatchError(409,"Subscription capacity reached.")
                    secret = secrets.token_hex(32)
                    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00","Z")
                    try:
                        db.execute("INSERT INTO subscriptions VALUES(?,?,?,?,'active',0)",
                                   (key,data["url"],secret,stamp))
                    except sqlite3.IntegrityError:
                        raise WatchError(409,"Receiver already subscribed.") from None
                    return 201, {"state":"active","secret":secret}
            if not row:
                return 200, {"state":"absent"}
            logs = db.execute("SELECT event,attempts,outcome,first_error,updated FROM deliveries "
                              "WHERE token=? ORDER BY updated DESC,event DESC LIMIT 10",(key,))
            return 200, {"state":row["state"],"failures":row["failures"],"recent":[dict(x) for x in logs]}

    def sync(self):
        # Pull durable non-synthetic events after the patrol commits, including interrupted windows.
        page = self.store.alerts(limit=60)
        with self.db() as db:
            for row in reversed(page["items"]):
                item = alerts.item(row)
                data = json.dumps(item,separators=(",",":"),allow_nan=False).encode()
                db.execute("""INSERT OR IGNORE INTO deliveries(token,event,payload)
                    SELECT token,?,? FROM subscriptions WHERE state='active' AND since<?""",
                    (item["id"],data,row["observed_at"]))
            for sub in db.execute("SELECT token FROM subscriptions"):
                # Keep more IDs than the entire source page to prevent replay after pruning.
                db.execute("""DELETE FROM deliveries WHERE token=? AND rowid NOT IN
                    (SELECT rowid FROM deliveries WHERE token=? ORDER BY rowid DESC LIMIT 120)""",
                    (sub[0],sub[0]))

    def claim(self,tick):
        with self.db() as db:
            db.execute("""UPDATE deliveries SET outcome='uncertain', first_error=COALESCE(first_error,'uncertain')
                WHERE outcome='sending' AND due<=?""",(tick,))
            db.execute("""UPDATE subscriptions SET state='disabled' WHERE token IN
                (SELECT token FROM deliveries WHERE outcome='uncertain' AND attempts>=3)""")
            job=db.execute("""SELECT d.*,s.secret,s.url FROM deliveries d JOIN subscriptions s USING(token)
                WHERE s.state='active' AND d.due<=? AND d.attempts<3
                AND d.outcome IN ('queued','retry','uncertain') ORDER BY d.rowid LIMIT 1""",(tick,)).fetchone()
            if not job:
                return None
            db.execute("UPDATE deliveries SET outcome='sending',attempts=attempts+1,due=?,updated=? "
                       "WHERE token=? AND event=?",(tick+300,tick,job["token"],job["event"]))
            return job

    def finish(self,job,tick,success,detail):
        with self.db() as db:
            # Cancellation may have removed the row while the request was in flight.
            owner=db.execute("SELECT failures FROM subscriptions WHERE token=? AND secret=?",
                             (job["token"],job["secret"])).fetchone()
            if not owner:
                return
            bad=0 if success else owner[0]+1
            stop=bad>=3 or not success and job["attempts"]>=2
            outcome="delivered" if success else "failed" if stop else "retry"
            changed=db.execute("""UPDATE deliveries SET outcome=?,first_error=COALESCE(first_error,?),updated=?
                WHERE token=? AND event=? AND attempts=? AND outcome='sending'""",
                (outcome,None if success else detail,tick,job["token"],job["event"],job["attempts"]+1))
            if changed.rowcount:
                db.execute("UPDATE subscriptions SET failures=?,state=? WHERE token=?",
                           (bad,"disabled" if stop else "active",job["token"]))

    def drain(self, transport=None, clock=time.time):
        self.sync()
        for _ in range(MAX_BATCH):
            tick=int(clock())
            job=self.claim(tick)
            if not job:
                return
            payload=job["payload"]
            mac=hmac.new(bytes.fromhex(job["secret"]),str(tick).encode()+b"."+payload,"sha256").hexdigest()
            headers={"Content-Type":"application/json","X-TailCheck-ID":job["event"],
                     "X-TailCheck-Timestamp":str(tick),"X-TailCheck-Signature":"sha256="+mac}
            try:
                code=bounded_call(SLOTS,TIMEOUT,lambda j=job,p=payload,h=headers:
                                  (transport or deliver)(j["url"],p,h))
                success=200<=code<300
                detail="http_"+str(code)
            except Exception:
                success,detail=False,"unconfirmed"
            self.finish(job,int(clock()),success,detail)

GUIDE="""POST /api/webhooks
  Same-origin JSON with action (subscribe, status or unsubscribe) and client-generated token
  (32 random bytes as lowercase hex). Include url only on subscribe. Exact approved HTTPS URLs only.
  Signing secret appears once on 201. Poll status for delivery outcomes. No guaranteed delivery.
"""
SPEC={"post":{"summary":"Manage signed patrol notifications on approved HTTPS receivers",
      "requestBody":{"required":True,"content":{"application/json":{"schema":{"type":"object",
      "additionalProperties":False,"required":["action","token"],"properties":{
          "token":{"type":"string","pattern":"^[0-9a-f]{64}$","writeOnly":True},
          "action":{"type":"string","enum":["subscribe","unsubscribe","status"]},
          "url":{"type":"string","description":"Required only with subscribe"}}}}}},
      "responses":{"201":{"description":"Subscribed. Store the one-time signing secret privately"},
                   "200":{"description":"Active, disabled or absent. No signing secret on replay."},
                   "400":{"description":"Unapproved receiver, DNS or input error"},
                   "403":{"description":"Cross-site or missing configured HTTPS origin"},
                   "409":{"description":"Conflict or capacity reached"},
                   "429":{"description":"Rate limit"},
                   "503":{"description":"Storage unavailable"}}}}
