"""Bounded calls for optional features. No redirects, proxies or ambient credentials."""
import http.client
import json
import threading
from urllib.parse import urlsplit


def bounded_call(slots, seconds, call):
    """Include DNS and trickle time. Late calls retain their slot until they finish."""
    if not slots.acquire(False):
        raise TimeoutError()
    done, result = threading.Event(), []

    def run():
        try:
            result.append(call())
        except Exception as error:
            result.append(error)
        finally:
            slots.release()
            done.set()

    try:
        threading.Thread(target=run, daemon=True).start()
    except RuntimeError:
        slots.release()
        raise TimeoutError() from None
    if not done.wait(seconds) or not result:
        raise TimeoutError()
    if isinstance(result[0], Exception):
        raise result[0]
    return result[0]


def request(url, payload=None):
    """Callers enforce exact allowed origins and paths before constructing the URL."""
    parsed = urlsplit(url)
    conn = http.client.HTTPSConnection(parsed.hostname, timeout=5)
    try:
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        if payload is None:
            conn.request("GET", path, headers={"Accept": "application/json"})
        else:
            conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        with conn.getresponse() as reply:
            if reply.status != 200:
                return reply.status, None
            raw = reply.read(131073)
            if len(raw) > 131072:
                raise ValueError()
            return reply.status, json.loads(raw, parse_constant=reject)
    finally:
        conn.close()


def reject(_):
    raise ValueError()
