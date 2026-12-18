"""iTunes on the pool PC (Windows), driven through its COM interface from PowerShell.

Lets the Music page play / pause / skip iTunes (Apple Music library), set its volume, and pick its AirPlay
speakers (the WiiM). Announcements on the WiiM pause iTunes first and resume it afterwards.
Only works where iTunes is installed and meet-board runs in the signed-in user's session (not as a service).
"""
import json
import os
import subprocess
import threading

_lock = threading.Lock()
_last = {}

_PS = r'''
$ErrorActionPreference = 'Stop'
$cmd = $env:MB_ITUNES_CMD; $arg = $env:MB_ITUNES_ARG
$it = New-Object -ComObject iTunes.Application
switch ($cmd) {
  'playpause' { $it.PlayPause() }
  'play'      { $it.Play() }
  'pause'     { $it.Pause() }
  'next'      { $it.NextTrack() }
  'prev'      { $it.BackTrack() }
  'volume'    { $it.SoundVolume = [int]$arg }
  'search'    {
      $res = @()
      $hits = $it.LibraryPlaylist.Search($arg, 0)
      if ($hits) { $n = [Math]::Min($hits.Count, 60)
        for ($i = 1; $i -le $n; $i++) { $h = $hits.Item($i)
          $res += @{id = ('{0}.{1}.{2}.{3}' -f $h.SourceID, $h.PlaylistID, $h.TrackID, $h.TrackDatabaseID);
                    name = $h.Name; artist = $h.Artist; album = $h.Album; time = $h.Time} } }
      @{ok = $true; results = $res} | ConvertTo-Json -Compress -Depth 4
      return
  }
  'playlists' {
      $res = @()
      foreach ($src in $it.Sources) { if ($src.Kind -ne 1) { continue }
        foreach ($pl in $src.Playlists) { if ($pl.Kind -eq 2 -and $pl.Name) { $res += @{name = $pl.Name; count = $pl.Tracks.Count} } } }
      @{ok = $true; playlists = $res} | ConvertTo-Json -Compress -Depth 4
      return
  }
  'playlist'  {
      $res = @(); $pl = $it.LibrarySource.Playlists.ItemByName($arg)
      if ($pl) { $n = [Math]::Min($pl.Tracks.Count, 300)
        for ($i = 1; $i -le $n; $i++) { $h = $pl.Tracks.Item($i)
          $res += @{id = ('{0}.{1}.{2}.{3}' -f $h.SourceID, $h.PlaylistID, $h.TrackID, $h.TrackDatabaseID);
                    name = $h.Name; artist = $h.Artist; album = $h.Album; time = $h.Time} } }
      @{ok = $true; results = $res} | ConvertTo-Json -Compress -Depth 4
      return
  }
  'playid'    { $p = $arg -split '\.'; $it.GetITObjectByID([int]$p[0], [int]$p[1], [int]$p[2], [int]$p[3]).Play() }
  'speakers'  {
      $want = @($arg -split '\|' | Where-Object { $_ -ne '' })
      foreach ($d in $it.AirPlayDevices) { $d.Selected = ($want -contains $d.Name) }
  }
}
$t = $it.CurrentTrack
$devs = @()
try { foreach ($d in $it.AirPlayDevices) { $devs += @{name = $d.Name; selected = [bool]$d.Selected; active = [bool]$d.Active; available = [bool]$d.Available} } } catch {}
$o = @{ok = $true; state = $it.PlayerState; volume = $it.SoundVolume;
       track = $(if ($t) { $t.Name } else { '' }); artist = $(if ($t) { $t.Artist } else { '' });
       album = $(if ($t) { $t.Album } else { '' }); position = $it.PlayerPosition;
       duration = $(if ($t) { $t.Duration } else { 0 }); speakers = $devs}
$o | ConvertTo-Json -Compress -Depth 4
'''


def available():
    return os.name == 'nt'


def run(cmd='status', arg=''):
    """Run one iTunes command and return its status: {ok, state (0 stopped, 1 playing, 2/3 seeking), volume,
    track, artist, album, position, duration, speakers: [{name, selected, active, available}]} or {ok: False, error}."""
    if not available():
        return {'ok': False, 'error': 'iTunes control only works on the Windows pool PC'}
    env = dict(os.environ, MB_ITUNES_CMD=cmd, MB_ITUNES_ARG=str(arg or ''))
    # one call at a time; a status poll never waits behind a stuck call (iTunes with a dialog open
    # blocks every call until someone closes it) - it gets the last answer instead
    if not _lock.acquire(timeout=0 if cmd == 'status' else 30):
        d = dict(_last) if _last else {'ok': False}
        d['ok'] = False
        d['error'] = 'iTunes is not answering - is a window or dialog open in iTunes on the pool PC?'
        return d
    try:
        try:
            p = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                '-Command', _PS], capture_output=True, text=True, timeout=(12 if cmd == 'status' else 40), env=env,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': 'iTunes is not answering - is a window or dialog open in iTunes on the pool PC?'}
        except Exception as e:          # noqa: BLE001
            return {'ok': False, 'error': 'could not run PowerShell (%s)' % str(e)[:120]}
    finally:
        _lock.release()
    out = (p.stdout or '').strip().splitlines()
    if p.returncode != 0 or not out:
        err = (p.stderr or p.stdout or '').strip().splitlines()
        return {'ok': False, 'error': (err[0] if err else 'iTunes did not answer')[:200]}
    try:
        d = json.loads(out[-1])
    except ValueError:
        return {'ok': False, 'error': 'unexpected answer from iTunes'}
    sp = d.get('speakers')
    _last.clear(); _last.update(d) if cmd == 'status' else None
    d['speakers'] = sp if isinstance(sp, list) else ([sp] if isinstance(sp, dict) else [])
    if 'playlists' in d:
        r = d.get('playlists')
        d['playlists'] = r if isinstance(r, list) else ([r] if isinstance(r, dict) else [])
    if 'results' in d:
        r = d.get('results')
        d['results'] = r if isinstance(r, list) else ([r] if isinstance(r, dict) else [])
    return d


_paused_for_ann = {'on': False}


def pause_for_announcement():
    """Before an announcement on the WiiM: pause iTunes if it's playing (remember to resume)."""
    if not available():
        return
    s = run('status')
    if s.get('ok') and s.get('state') == 1:
        run('pause')
        _paused_for_ann['on'] = True


def resume_after_announcement():
    if _paused_for_ann['on']:
        _paused_for_ann['on'] = False
        run('play')
