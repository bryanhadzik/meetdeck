"""meet-board's console core: the small part that runs all meet long, so the rest can restart at any time.

It owns
- the timing console's serial port: it reads the CTS feed and hands the raw bytes to the meet board
  (127.0.0.1:5003; CTS_Scoreboard reads it like a serial port, socket://), and
- the front door on port 5000: every page, scoreboard TV and the stream overlay talks to the core. It passes HTTP
  through to the meet board (127.0.0.1:5002) and relays the live updates (Socket.IO) between the pages and the meet
  board over a local link (127.0.0.1:5004, JSON lines).

When the meet board restarts (an update to its code), the screens stay connected to the core: they keep their last
picture, the race clock and lane times keep coming from the core's own reading of the console, and when the meet
board is back it sends everything again. Screens only reload when their own page files changed (between races).

Changes here need a full restart of meet-board (MeetDeck's updater treats core.py and cts_signal.py that way), so
keep it small and boring.
"""
import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import traceback

import flask
import flask_socketio
import serial

import cts_signal

DATA = os.environ.get("MEETBOARD_DATA") or os.getcwd()
HOST = os.environ.get("MEETBOARD_HOST", "0.0.0.0")
BACKEND_PORT = int(os.environ.get("MEETBOARD_BACKEND_PORT", "5002"))
RAW_PORT = int(os.environ.get("MEETBOARD_RAW_PORT", "5003"))
LINK_PORT = int(os.environ.get("MEETBOARD_LINK_PORT", "5004"))
NAMESPACES = ("/scoreboard", "/music")
BOOT = "%x" % int(time.time() * 1000)


def _settings():
    try:
        with open(os.path.join(DATA, "settings.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


PUBLIC_PORT = int(os.environ.get("MEETBOARD_PORT") or _settings().get("http_port", 5000) or 5000)

app = flask.Flask(__name__)
app.config["SECRET_KEY"] = os.urandom(16).hex()
socketio = flask_socketio.SocketIO(app, async_mode="threading", max_http_buffer_size=20_000_000)

STATE = {"port": "", "format": "", "open": False, "error": "", "bytes": 0, "since": 0.0,
         "backend": False, "backend_since": 0.0, "pages": 0}
EVENTS = []                                     # the last link and serial happenings, for /_core/status


def note(msg):
    print("core: " + msg)
    EVENTS.append(time.strftime("%H:%M:%S ") + msg)
    del EVENTS[:-30]


# ---------------------------------------------------------------- serial port -> raw clients (+ our own decode)
WANT = {"port": _settings().get("serial_port") or "", "format": _settings().get("serial_format") or "9600-8N1"}
_raw_clients = []
_raw_lock = threading.Lock()


def _serial_params(fmt):
    m = re.match(r"^(\d+)-([78])([NEO])([12])$", cts_signal.base_format(fmt or "")) or re.match(r"^(\d+)-([78])([NEO])([12])$", "9600-8N1")
    baud, bits, par, stop = m.groups()
    return {"baudrate": int(baud), "bytesize": {"7": serial.SEVENBITS, "8": serial.EIGHTBITS}[bits],
            "parity": {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD}[par],
            "stopbits": {"1": serial.STOPBITS_ONE, "2": serial.STOPBITS_TWO}[stop]}


def _fanout(chunk):
    with _raw_lock:
        for c in list(_raw_clients):
            try:
                c.sendall(chunk)
            except OSError:
                _raw_clients.remove(c)
                try:
                    c.close()
                except OSError:
                    pass


def _file_source(path):
    """For testing without a console: 'file:<capture.bin>' plays a raw capture at 9600 baud, over and over."""
    data = open(path, "rb").read()
    while WANT["port"] == "file:" + path:
        for i in range(0, len(data), 96):
            if WANT["port"] != "file:" + path:
                return
            yield data[i:i + 96]
            time.sleep(0.1)
        time.sleep(2.0)


def serial_worker():
    last_err = None
    while True:
        port, fmt = WANT["port"], WANT["format"]
        STATE.update(port=port, format=fmt)
        try:
            if not port:
                raise serial.SerialException("no serial port selected")
            dec.reset(cts_signal.is_inverted(fmt))
            if port.startswith("file:"):
                STATE.update(open=True, error="", since=time.time())
                for chunk in _file_source(port[5:]):
                    STATE["bytes"] += len(chunk)
                    _fanout(chunk)
                    dec.feed(chunk)
                continue
            with serial.Serial(port, timeout=0, **_serial_params(fmt)) as f:
                note("reading the console on %s (%s)" % (port, fmt))
                STATE.update(open=True, error="", since=time.time())
                last_err = None
                while port == WANT["port"] and fmt == WANT["format"]:
                    chunk = f.read(256)
                    if not chunk:
                        time.sleep(0.01)
                        continue
                    STATE["bytes"] += len(chunk)
                    _fanout(chunk)
                    dec.feed(chunk)
        except Exception as e:
            STATE.update(open=False, error=str(e))
            if str(e) != last_err:
                note("serial port %s unavailable (%s); retrying" % (port, e))
                last_err = str(e)
            for _ in range(20):                 # 5 s, or sooner when the meet board asks for another port
                if (port, fmt) != (WANT["port"], WANT["format"]):
                    break
                time.sleep(0.25)
        STATE["open"] = False


def raw_server():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name != "nt":            # (on Windows that would let a second core take the same port)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", RAW_PORT))
    s.listen(8)
    while True:
        c, _ = s.accept()
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        c.settimeout(2.0)
        with _raw_lock:
            _raw_clients.append(c)


def _digit(c):
    c = (c & 0x0F) ^ 0x0F
    return " " if c > 9 else "%i" % c


_ZERO_FILL = re.compile(r"(:)\s(?=\d)")


class Decoder:
    """Just enough of the CTS feed to keep the clock and the lane times going on the screens while the meet board
    restarts (the meet board's own parser does the rest: names, race states, results)."""

    def __init__(self):
        self.reset(False)

    def reset(self, inverted):
        self.rf = cts_signal.Reframer(inverted)
        self.confirm = cts_signal.Confirmer() if inverted else None
        self.rec = []
        self.lanes = {ch: [0] * 8 for ch in range(1, 11)}
        self.clock = [0] * 8
        self.running_time = ""
        self.pending = {}

    def feed(self, chunk):
        for raw in chunk:
            for c in self.rf.feed(raw):
                if (c & 0x80) or len(self.rec) > 8:
                    if self.rec and (self.confirm is None or self.confirm.accept(self.rec)):
                        self._record(self.rec)
                    self.rec = []
                self.rec.append(c)

    def _record(self, rec):
        try:
            c = rec[0]
            running = bool(c & 0x40)
            if c & 0x01:                     # format display: not ours
                return
            ch = ((c & 0x3E) >> 1) ^ 0x1F
            body = rec[1:]
            if ch == 0:
                for b in body:
                    self.clock[(b >> 4) & 0x0F & 7] = b
                t = _digit(self.clock[2]) + _digit(self.clock[3])
                t += ":" if t.strip() else " "
                t += _digit(self.clock[4]) + _digit(self.clock[5])
                t += "." if t.strip() else " "
                t += _digit(self.clock[6]) + _digit(self.clock[7])
                self.running_time = t
                self.pending["running_time"] = _ZERO_FILL.sub(r"\g<1>0", t)
            elif 1 <= ch <= 10:
                li = self.lanes[ch]
                for b in body:
                    li[(b >> 4) & 0x0F & 7] = b
                self.pending["lane_place%i" % ch] = _digit(li[1])
                self.pending["lane_running%i" % ch] = running
                if not running:
                    t = _digit(li[2]) + _digit(li[3])
                    t += ":" if t.strip() else " "
                    t += _digit(li[4]) + _digit(li[5])
                    t += "." if t.strip() else " "
                    t += _digit(li[6]) + _digit(li[7])
                    self.pending["lane_time%i" % ch] = _ZERO_FILL.sub(r"\g<1>0", t)
        except IndexError:
            pass

    def take(self):
        out, self.pending = self.pending, {}
        return out


dec = Decoder()


def stand_in_worker():
    """While the meet board is away: the clock and lane times keep going on the screens, once a second."""
    while True:
        time.sleep(1.0)
        u = dec.take()
        if STATE["backend"] or not u:
            continue
        live = CACHE["/scoreboard"].setdefault("update_scoreboard", {})
        live.update(u)
        socketio.emit("update_scoreboard", u, namespace="/scoreboard")


# ---------------------------------------------------------------- the link to the meet board
CACHE = {ns: {} for ns in NAMESPACES}           # last broadcast of each event, for screens that connect meanwhile
CLIENTS = {}                                    # sid -> {ns, env}
_link = {"sock": None}
_link_lock = threading.Lock()


def _to_backend(msg):
    s = _link["sock"]
    if not s:
        return False
    try:
        with _link_lock:
            s.sendall((json.dumps(msg, default=str) + "\n").encode())
        return True
    except OSError:
        return False


def _from_backend(msg):
    if msg.get("t") != "emit":
        return
    ns, ev, args = msg.get("ns") or "/", msg.get("event"), msg.get("args") or []
    to, skip = msg.get("to"), msg.get("skip")
    if to is None and ns in CACHE and ev:
        if ev == "update_scoreboard" and args and isinstance(args[0], dict):
            CACHE[ns].setdefault(ev, {}).update(args[0])
        else:
            CACHE[ns][ev] = args[0] if args else None
    kw = {"namespace": ns}
    if to is not None:
        kw["to"] = to
    if skip:
        kw["skip_sid"] = skip
    socketio.emit(ev, *args, **kw)


def link_server():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name != "nt":            # (on Windows that would let a second core take the same port)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", LINK_PORT))
    s.listen(2)
    while True:
        c, peer = s.accept()
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=_link_reader, args=(c,), daemon=True).start()   # it counts once it says hello


def _link_reader(c):
    n = 0
    try:
        f = c.makefile("rb")
        for line in f:
            n += 1
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("t") == "hello":
                old, _link["sock"] = _link["sock"], c           # the newest meet board wins
                if old is not None and old is not c:
                    try:
                        old.close()
                    except OSError:
                        pass
                STATE.update(backend=True, backend_since=time.time())
                note("the meet board is up (%s, pid %s)" % (msg.get("version", "?"), msg.get("pid", "?")))
                dec.take()                            # it sends the live race itself from here on
                for sid, cl in list(CLIENTS.items()):  # everyone is "connecting" to the new meet board
                    _to_backend({"t": "client", "kind": "connect", "sid": sid, "ns": cl["ns"], "env": cl["env"]})
                continue
            _from_backend(msg)
    except Exception as e:
        note("link read error: %r" % e)
    finally:
        try:
            c.close()
        except OSError:
            pass
        if _link["sock"] is c:
            _link["sock"] = None
            STATE.update(backend=False, backend_since=time.time())
            note("the meet board went away (%d lines from it) - keeping the screens going" % n)


def _env():
    r = flask.request
    return {"remote_addr": r.headers.get("X-Forwarded-For", r.remote_addr), "referer": r.headers.get("Referer", ""),
            "path": r.path, "query": r.query_string.decode("latin-1")}


def _on_connect(ns):
    def handler(auth=None):
        sid = flask.request.sid
        CLIENTS[sid] = {"ns": ns, "env": _env()}
        STATE["pages"] = len(CLIENTS)
        if not _to_backend({"t": "client", "kind": "connect", "sid": sid, "ns": ns, "env": CLIENTS[sid]["env"]}):
            for ev, val in CACHE[ns].items():    # the meet board is restarting: what it last said
                flask_socketio.emit(ev, val)
    return handler


def _on_disconnect(ns):
    def handler(*_a):
        sid = flask.request.sid
        cl = CLIENTS.pop(sid, None)
        STATE["pages"] = len(CLIENTS)
        if cl:
            _to_backend({"t": "client", "kind": "disconnect", "sid": sid, "ns": ns, "env": cl["env"]})
    return handler


def _on_any(ns):
    def handler(event, *args):
        sid = flask.request.sid
        _to_backend({"t": "client", "kind": "event", "sid": sid, "ns": ns, "event": event, "args": list(args),
                     "env": (CLIENTS.get(sid) or {}).get("env") or _env()})
    return handler


for _ns in NAMESPACES:
    socketio.on_event("connect", _on_connect(_ns), namespace=_ns)
    socketio.on_event("disconnect", _on_disconnect(_ns), namespace=_ns)
    socketio.on_event("*", _on_any(_ns), namespace=_ns)


# ---------------------------------------------------------------- HTTP: straight through to the meet board
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding",
       "upgrade", "content-length", "host"}


@app.route("/_core/status")
def core_status():
    return flask.jsonify({**STATE, "boot": BOOT, "raw_clients": len(_raw_clients), "events": EVENTS[-30:]})


@app.route("/_core/serial", methods=["POST"])
def core_serial():
    """The meet board says which port and format to read (its Settings, or Find the right format)."""
    if flask.request.remote_addr not in ("127.0.0.1", "::1"):
        return flask.jsonify({"error": "this PC only"}), 403
    d = flask.request.get_json(silent=True) or {}
    if (d.get("port"), d.get("format")) != (WANT["port"], WANT["format"]):
        note("the meet board asks for %s (%s)" % (d.get("port"), d.get("format")))
    WANT.update(port=str(d.get("port") or ""), format=str(d.get("format") or "9600-8N1"))
    return flask.jsonify({"ok": True, **STATE})


DOWN_PAGE = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=3><title>meet board</title>"
             "<body style='font:20px system-ui;background:#111;color:#ccc;display:grid;place-items:center;height:90vh'>"
             "<div>The meet board is restarting&hellip; this page comes back by itself.</div>")


@app.route("/", defaults={"path": ""}, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
@app.route("/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def proxy(path):
    r = flask.request
    url = r.full_path if r.query_string else r.path
    headers = {k: v for k, v in r.headers.items() if k.lower() not in HOP}
    headers["Host"] = r.host
    headers["X-Forwarded-For"] = r.remote_addr or ""
    headers["X-Forwarded-Proto"] = r.scheme
    length = r.content_length
    body = r.stream.read() if (length or r.headers.get("Transfer-Encoding")) else None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=300)
        conn.request(r.method, url, body=body, headers=headers)
        resp = conn.getresponse()
    except OSError:
        if r.path.startswith("/api/"):
            return flask.jsonify({"error": "the meet board is restarting - try again in a few seconds"}), 503
        return flask.Response(DOWN_PAGE, status=503, mimetype="text/html")
    out = [(k, v) for k, v in resp.getheaders() if k.lower() not in HOP]

    def stream():
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            conn.close()
    cl = resp.getheader("Content-Length")
    if cl:
        out.append(("Content-Length", cl))
    return flask.Response(stream(), status=resp.status, headers=out, direct_passthrough=True)


def main():
    print("meet-board console core %s: port %d -> meet board on %d" % (BOOT, PUBLIC_PORT, BACKEND_PORT))
    for fn in (raw_server, link_server, serial_worker, stand_in_worker):
        threading.Thread(target=fn, daemon=True, name=fn.__name__).start()
    try:                    # phones' mic page needs https: the same front door over TLS (meet-board's certificate)
        import https_server
        st = _settings()
        if int(st.get("https_port", 5443) or 0):
            https_server.start(app, int(st.get("https_port", 5443) or 0), os.path.join(DATA, "https"))
    except Exception:
        traceback.print_exc()
    socketio.run(app, host=HOST, port=PUBLIC_PORT, allow_unsafe_werkzeug=True)


if __name__ == "__main__":
    main()
