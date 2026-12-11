"""Google Drive write access by signing in with Google (no Apps Script to set up).

Sign-in uses Google's device flow (the one TVs use): MeetDeck shows a short code, the user opens google.com/device on
any phone or computer, enters it and allows access. MeetDeck only asks for the drive.file permission: it can see and
change only files it created and folders the user picks for it in Google's folder picker, nothing else in their Drive.

The OAuth client is MeetDeck's own (one Google Cloud project, set up once by the developer). A device-flow client's
secret isn't really secret (it ships in every copy), Google expects that for installed apps.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"

# MeetDeck's Google Cloud project (filled in once it's created). Environment variables override, for testing.
# Google Cloud project "MeetDeck" (meetdeck-516919, owned by bryan@hadzik.org): a "TVs and Limited Input devices"
# OAuth client and an API key restricted to the Picker API. The values live in app/google_client.json, which is
# kept out of git (windows/build.sh copies it into builds; made from .secrets/google.env). Environment variables
# MEETDECK_GOOGLE_* override it, for testing.
def _cfg() -> dict:
    try:
        return json.loads((Path(__file__).resolve().parent / "google_client.json").read_text())
    except (OSError, ValueError):
        return {}


_C = _cfg()
CLIENT_ID = os.environ.get("MEETDECK_GOOGLE_CLIENT_ID", _C.get("client_id", ""))
CLIENT_SECRET = os.environ.get("MEETDECK_GOOGLE_CLIENT_SECRET", _C.get("client_secret", ""))
API_KEY = os.environ.get("MEETDECK_GOOGLE_API_KEY", _C.get("api_key", ""))      # the folder picker only
APP_ID = os.environ.get("MEETDECK_GOOGLE_APP_ID", _C.get("app_id", ""))         # project number: the picker grants access to this app


class DriveError(RuntimeError):
    pass


def configured() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


def _post(url: str, form: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            raise DriveError(f"Google answered {e.code}")


# ---------------- signing in ----------------
def start() -> dict:
    """Ask Google for a sign-in code: {device_code, user_code, verification_url, expires_in, interval}."""
    if not configured():
        raise DriveError("This copy of MeetDeck has no Google sign-in set up")
    r = _post("https://oauth2.googleapis.com/device/code", {"client_id": CLIENT_ID, "scope": SCOPE})
    if r.get("error"):
        raise DriveError(r.get("error_description") or r["error"])
    return r


def poll(device_code: str) -> dict:
    """One check whether the user has allowed access yet: {pending: True} / {slow: True} / {denied: msg} / tokens."""
    r = _post("https://oauth2.googleapis.com/token", {
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "device_code": device_code,
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
    err = r.get("error")
    if err == "authorization_pending":
        return {"pending": True}
    if err == "slow_down":
        return {"slow": True}
    if err:
        return {"denied": {"access_denied": "Access wasn't allowed", "expired_token": "The code ran out - start again"}
                .get(err, r.get("error_description") or err)}
    return r


_cache = {"token": "", "until": 0.0, "refresh": ""}
_lock = threading.Lock()


def access_token(refresh: str) -> str:
    """A current access token from the saved refresh token (kept until a minute before it runs out)."""
    with _lock:
        if _cache["refresh"] == refresh and time.time() < _cache["until"]:
            return _cache["token"]
        r = _post("https://oauth2.googleapis.com/token", {
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "refresh_token": refresh, "grant_type": "refresh_token"})
        if r.get("error"):
            raise DriveError("Google sign-in has stopped working - sign in again on the Setup page"
                             if r["error"] == "invalid_grant" else (r.get("error_description") or r["error"]))
        _cache.update(token=r["access_token"], until=time.time() + int(r.get("expires_in", 3600)) - 60, refresh=refresh)
        return r["access_token"]


def revoke(refresh: str):
    try:
        _post("https://oauth2.googleapis.com/revoke", {"token": refresh})
    except Exception:
        pass
    _cache.update(token="", until=0.0, refresh="")


# ---------------- the Drive API ----------------
def _api(tok: str, method: str, url: str, body: bytes | None = None, ctype: str = "application/json", headers=None):
    h = {"Authorization": f"Bearer {tok}", **(headers or {})}
    if body is not None:
        h["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        return urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(txt)["error"]["message"]
        except Exception:
            msg = txt[:200]
        if e.code == 404:
            raise DriveError("MeetDeck can't reach that Drive folder any more - pick it again on the Setup page")
        raise DriveError(f"Google Drive: {msg}")


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def about(tok: str) -> dict:
    return json.loads(_api(tok, "GET", "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName)").read())["user"]


def folder_info(tok: str, fid: str) -> dict:
    return json.loads(_api(tok, "GET", f"https://www.googleapis.com/drive/v3/files/{fid}?fields=id,name,mimeType,capabilities(canAddChildren)&supportsAllDrives=true").read())


def ensure(tok: str, root: str, path: list) -> str:
    """The folder root/path[0]/path[1]/..., made where missing. Only folders MeetDeck made are visible to it, so a
    folder of the same name made by hand gets a MeetDeck twin next to it."""
    fid = root
    for name in path or []:
        q = f"'{fid}' in parents and name = '{_q(name)}' and mimeType = '{FOLDER}' and trashed = false"
        r = json.loads(_api(tok, "GET", "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(
            {"q": q, "fields": "files(id)", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})).read())
        if r.get("files"):
            fid = r["files"][0]["id"]
        else:
            body = json.dumps({"name": name, "mimeType": FOLDER, "parents": [fid]}).encode()
            fid = json.loads(_api(tok, "POST", "https://www.googleapis.com/drive/v3/files?supportsAllDrives=true&fields=id", body).read())["id"]
    return fid


def upload(tok: str, root: str, path: list, name: str, data: bytes, mime: str = "application/zip") -> dict:
    """Put a file in root/path (resumable upload: backups can be tens of MB)."""
    parent = ensure(tok, root, path)
    meta = json.dumps({"name": name, "parents": [parent]}).encode()
    r = _api(tok, "POST", "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true&fields=id",
             meta, "application/json; charset=UTF-8", {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(data))})
    loc = r.headers.get("Location")
    if not loc:
        raise DriveError("Google Drive didn't start the upload")
    # in 8 MB pieces, each with its own time limit and a couple of retries: a slow uplink can't time the whole thing out
    n, step, pos = len(data), 8 * 1024 * 1024, 0
    while True:
        end = min(n, pos + step)
        for attempt in range(4):
            req = urllib.request.Request(loc, data=data[pos:end], method="PUT", headers={
                "Content-Type": mime, "Content-Range": f"bytes {pos}-{end - 1}/{n}" if n else "bytes */0"})
            try:
                r = urllib.request.urlopen(req, timeout=180)
                return {"id": json.loads(r.read()).get("id", "")}          # 200/201: the whole file is there
            except urllib.error.HTTPError as e:
                if e.code == 308:                                        # piece taken: carry on from where Drive is
                    rng = e.headers.get("Range") or ""
                    pos = int(rng.rsplit("-", 1)[1]) + 1 if "-" in rng else 0
                    break
                if attempt == 3 or e.code < 500:
                    raise DriveError(f"Google Drive: upload failed ({e.code})")
            except (OSError, TimeoutError):
                if attempt == 3:
                    raise
            time.sleep(3 * (attempt + 1))
