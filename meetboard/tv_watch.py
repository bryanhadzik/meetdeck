"""TV check: are the pool's TVs up on Fully Kiosk Browser and showing a meet-board page?

Settings > Screens > TVs lists each TV's IP address (and a name). Every 30 s, for each TV:
  1. Fully's remote-admin port (2323) answers          -> the Fully app is running
     (Fully > Settings > Remote Administration; on by default on the pool TVs)
  2. a meet-board page (/web/meetboard, /web/home, ...) has a live connection from that address
                                                        -> the TV is showing the meet board
  3. with Fully's remote-admin password saved here, Fully's deviceInfo also says which app is in
     front and whether the screen is on (without it, step 2 is the "in front" check)
  If Fully doesn't answer, a ping tells "on, but Fully isn't running" from "off / not on the network".

A TV is only called out after it has been wrong for GRACE seconds, so a page reloading or the
server restarting doesn't raise a warning. Nothing here changes the TVs; it only looks.
"""
import ipaddress
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

FULLY_PORT = 2323
FULLY_PKG = 'de.ozerov.fully'
EVERY = 30          # seconds between checks
GRACE = 50          # seconds a TV must be wrong before it's a warning
BOOT_GRACE = 90     # after meet-board starts, give the TVs time to reconnect


def parse_list(text):
    """'192.168.8.219 Pool TV' per line (or comma separated) -> [{ip, name}]. Bad lines -> errors."""
    out, errs, seen = [], [], set()
    for raw in str(text or '').replace(',', '\n').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        ip, _, name = line.partition(' ')
        try:
            ip = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            errs.append(line)
            continue
        if ip in seen:
            continue
        seen.add(ip)
        out.append({'ip': ip, 'name': name.strip()[:40]})
    return out, errs


def _tcp_open(ip, port, timeout=1.5):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _ping(ip):
    win = sys.platform.startswith('win')
    cmd = ['ping', '-n', '1', '-w', '1000', ip] if win else ['ping', '-c', '1', '-W', '1', ip]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
                           creationflags=0x08000000 if win else 0)    # CREATE_NO_WINDOW
    except Exception:
        return None
    # Windows ping can exit 0 on "Destination host unreachable" from the gateway: look for a TTL
    return r.returncode == 0 and b'TTL=' in r.stdout.upper()


def _fully_info(ip, password, timeout=3):
    """Fully's deviceInfo (needs the remote-admin password). None = couldn't read it, {'login': False} = wrong password."""
    q = urllib.parse.urlencode({'cmd': 'deviceInfo', 'type': 'json', 'password': password})
    try:
        with urllib.request.urlopen('http://%s:%d/?%s' % (ip, FULLY_PORT, q), timeout=timeout) as r:
            d = json.loads(r.read().decode('utf-8', 'replace') or '{}')
    except Exception:
        return None
    if isinstance(d, dict) and d.get('status') == 'Error':
        return {'login': False}
    return d if isinstance(d, dict) else None


class TVWatch:
    def __init__(self, settings, save):
        self.settings = settings
        self.save = save
        self.boot = time.time()
        self.clients = {}            # socket sid -> {ip, page, since}
        self.results = {}            # ip -> result
        self.bad_since = {}          # ip -> first time it was seen wrong
        self.checked_at = None
        self.lock = threading.Lock()
        self.kick = threading.Event()
        self.bad_pw = None           # a password Fully turned down: not sent again until it changes

    # ---- meet-board pages (the /scoreboard socket) --------------------------------------
    def connected(self, sid, ip, page):
        with self.lock:
            self.clients[sid] = {'ip': ip or '', 'page': page or '', 'since': time.time()}

    def disconnected(self, sid):
        with self.lock:
            self.clients.pop(sid, None)

    def pages_from(self, ip):
        with self.lock:
            return sorted({c['page'] or '?' for c in self.clients.values() if c['ip'] == ip})

    # ---- settings -----------------------------------------------------------------------
    def tvs(self):
        v = self.settings.get('tv_screens') or []
        return [t for t in v if isinstance(t, dict) and t.get('ip')]

    def set_config(self, tvs=None, password=None):
        if tvs is not None:
            self.settings['tv_screens'] = tvs
            keep = {t['ip'] for t in tvs}
            with self.lock:
                self.results = {k: v for k, v in self.results.items() if k in keep}
                self.bad_since = {k: v for k, v in self.bad_since.items() if k in keep}
        if password is not None:
            self.settings['tv_fully_password'] = password
        self.save()
        self.kick.set()

    # ---- the check ----------------------------------------------------------------------
    def check_one(self, tv):
        ip = tv['ip']
        name = tv.get('name') or ip
        pages = self.pages_from(ip)
        fully = _tcp_open(ip, FULLY_PORT)
        r = {'ip': ip, 'name': name, 'pages': pages, 'fully': fully, 'state': 'ok', 'text': ''}
        pw = self.settings.get('tv_fully_password') or ''
        if pw and pw == self.bad_pw:
            r['fully_login'] = False
            info = None
        else:
            info = _fully_info(ip, pw) if (fully and pw) else None
        if info is not None:
            if info.get('login') is False:
                r['fully_login'] = False
                self.bad_pw = pw
            else:
                fg = str(info.get('foreground') or '')
                r['foreground'] = fg
                r['screen_on'] = info.get('isScreenOn')
                r['url'] = str(info.get('currentPage') or '')[:200]
        if not fully:
            up = _ping(ip)
            r['ping'] = up
            if pages:      # a meet-board page is connected from it, so it's up; just not Fully (another browser)
                r['state'], r['text'] = 'no_fully', 'showing the meet board, but not in Fully'
            elif up:
                r['state'], r['text'] = 'no_fully', 'on, but Fully isn\'t running'
            else:
                r['state'], r['text'] = 'off', 'not answering (off or off the network)'
        elif r.get('foreground') and r['foreground'] != FULLY_PKG:
            r['state'], r['text'] = 'background', 'Fully is in the background (%s in front)' % r['foreground']
        elif r.get('screen_on') is False:
            r['state'], r['text'] = 'screen_off', 'Fully is up but the screen is off'
        elif not pages:
            r['state'], r['text'] = 'no_page', 'Fully is running but not showing the meet board'
        return r

    def check_all(self):
        tvs = self.tvs()
        now = time.time()
        res = {}
        for tv in tvs:
            try:
                res[tv['ip']] = self.check_one(tv)
            except Exception as e:
                res[tv['ip']] = {'ip': tv['ip'], 'name': tv.get('name') or tv['ip'], 'state': 'error', 'text': str(e)[:120]}
        with self.lock:
            for ip, r in res.items():
                if r['state'] == 'ok':
                    self.bad_since.pop(ip, None)
                else:
                    self.bad_since.setdefault(ip, now)
            self.results = res
            self.checked_at = now

    def run(self):
        while True:
            try:
                if self.tvs():
                    self.check_all()
            except Exception as e:
                print('tv check:', e)
            self.kick.wait(EVERY)
            self.kick.clear()

    def start(self):
        threading.Thread(target=self.run, daemon=True, name='tv-watch').start()

    def status(self, full=False):
        """For the top bar and Settings. warn = only TVs that have been wrong past the grace time.
        full (logged in): also every connected meet-board page and its address, to find a TV's IP."""
        now = time.time()
        tvs = self.tvs()
        with self.lock:
            out = []
            for tv in tvs:
                r = dict(self.results.get(tv['ip']) or {'ip': tv['ip'], 'name': tv.get('name') or tv['ip'],
                                                       'state': 'checking', 'text': 'checking…'})
                r['name'] = tv.get('name') or tv['ip']
                since = self.bad_since.get(tv['ip'])
                r['warn'] = bool(since and r.get('state') not in ('ok', 'checking') and now - since >= GRACE
                                 and now - self.boot >= BOOT_GRACE)
                r['bad_for'] = round(now - since) if since else 0
                out.append(r)
            screens = [dict(c, age=round(now - c['since'])) for c in self.clients.values()]
        d = {'tvs': out, 'checked_at': self.checked_at, 'every': EVERY,
             'warn': [t for t in out if t['warn']]}
        if full:
            d['password_set'] = bool(self.settings.get('tv_fully_password'))
            d['screens'] = sorted(({'ip': s['ip'], 'page': s['page'], 'age': s['age']} for s in screens),
                                  key=lambda s: (s['ip'], s['page']))
        return d
