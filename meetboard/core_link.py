"""The meet board's side of the console core (core.py): when MEETBOARD_CORE=1 the screens talk to the core, not to us.

- Everything this app emits on Socket.IO goes to the core over the link (127.0.0.1:5004), which passes it to the
  screens. flask_socketio.emit inside a handler still answers just the screen that asked.
- The screens' events (connect, disconnect, next_heat, music_cmd ...) arrive from the core and run the same
  @socketio.on handlers as before, with flask.request.sid / remote_addr / Referer set as if the screen were here.
- The console's bytes come from the core too (socket://127.0.0.1:5003) - see CTS_Scoreboard.main_thread_worker.
"""
import contextvars
import json
import os
import socket
import threading
import time
import traceback

LINK_PORT = int(os.environ.get("MEETBOARD_LINK_PORT", "5004"))
RAW_URL = "socket://127.0.0.1:%s" % os.environ.get("MEETBOARD_RAW_PORT", "5003")
CORE_URL = "http://127.0.0.1:%s" % os.environ.get("MEETBOARD_PORT", "5000")

ON = os.environ.get("MEETBOARD_CORE") == "1"
HANDLERS = {}                                   # (event, namespace) -> function
_cur = contextvars.ContextVar("mb_core_client", default=(None, None))
_sock = {"s": None}
_lock = threading.Lock()
_hello = {}


def _send(msg):
    s = _sock["s"]
    if not s:
        return False
    try:
        data = (json.dumps(msg, default=str) + "\n").encode()
        with _lock:
            s.sendall(data)
        return True
    except OSError:
        return False


def emit(event, *args, namespace="/", to=None, room=None, skip_sid=None, include_self=True, callback=None, **_kw):
    """socketio.emit, through the core."""
    _send({"t": "emit", "event": event, "args": list(args), "ns": namespace or "/", "to": to or room, "skip": skip_sid})


def ctx_emit(event, *args, **kw):
    """flask_socketio.emit inside a handler: to the screen that's being handled, unless told otherwise."""
    sid, ns = _cur.get()
    namespace = kw.pop("namespace", None) or ns or "/"
    to = kw.pop("to", None) or kw.pop("room", None)
    broadcast = kw.pop("broadcast", False)
    if to is None and not broadcast:
        to = sid
    emit(event, *args, namespace=namespace, to=to, **kw)


def install(app, socketio, flask_socketio, hello):
    """Patch a just-made SocketIO so this app works behind the core. Call before any @socketio.on."""
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)
    orig_on = socketio.on

    def on(message, namespace=None):
        dec = orig_on(message, namespace=namespace)

        def wrap(fn):
            HANDLERS[(message, namespace or "/")] = fn
            return dec(fn)
        return wrap
    socketio.on = on
    socketio.emit = emit
    flask_socketio.emit = ctx_emit
    _hello.update(hello, pid=os.getpid())


def connect(app):
    """Join the core - once the app is ready (settings loaded, reader running): the screens' connects come in then."""
    threading.Thread(target=_link_worker, args=(app,), daemon=True, name="core-link").start()


def _dispatch(app, msg):
    import flask
    kind, ns, sid = msg.get("kind"), msg.get("ns") or "/", msg.get("sid")
    event = {"connect": "connect", "disconnect": "disconnect"}.get(kind) or msg.get("event")
    fn = HANDLERS.get((event, ns))
    if not fn:
        return
    env = msg.get("env") or {}
    path = env.get("path") or "/socket.io/"
    q = env.get("query") or ""
    with app.test_request_context(path + ("?" + q if q else ""), headers={"Referer": env.get("referer") or ""},
                                  environ_base={"REMOTE_ADDR": env.get("remote_addr") or "127.0.0.1"}):
        flask.request.sid = sid
        flask.request.namespace = ns
        token = _cur.set((sid, ns))
        try:
            if kind == "event":
                fn(*(msg.get("args") or []))
            else:
                fn()
        except Exception:
            traceback.print_exc()
        finally:
            _cur.reset(token)


_queues = {}
_qlock = threading.Lock()


def _queue_for(app, sid):
    """Each screen's events run in order, one at a time (as Socket.IO does), without holding up the others."""
    import queue
    with _qlock:
        q = _queues.get(sid)
        if q is None:
            q = _queues[sid] = queue.Queue()

            def run():
                while True:
                    try:
                        m = q.get(timeout=120)
                    except queue.Empty:
                        with _qlock:
                            if q.empty():
                                _queues.pop(sid, None)
                                return
                        continue
                    _dispatch(app, m)
            threading.Thread(target=run, daemon=True, name="screen-" + str(sid)[:8]).start()
        return q


def _link_worker(app):
    while True:
        try:
            s = socket.create_connection(("127.0.0.1", LINK_PORT), timeout=5)
            s.settimeout(None)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _sock["s"] = s
            _send({"t": "hello", **_hello})
            print("meet board: connected to the console core")
            for line in s.makefile("rb"):
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("t") == "client":
                    _queue_for(app, msg.get("sid")).put(msg)
        except Exception as x:              # whatever happens, try again in a second
            if not isinstance(x, OSError):
                traceback.print_exc()
        _sock["s"] = None
        time.sleep(1.0)


def tell_serial(port, fmt):
    """Which port and format the core should read (it owns the serial port)."""
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request(CORE_URL + "/_core/serial", data=json.dumps({"port": port, "format": fmt}).encode(),
                                                      headers={"Content-Type": "application/json"}, method="POST"), timeout=5).read()
        return True
    except Exception as x:
        print("meet board: couldn't tell the core the serial port:", x)
        return False
