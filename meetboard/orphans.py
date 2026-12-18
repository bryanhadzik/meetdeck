"""ffmpeg recorders left running by an earlier meet-board (an update or restart ends meet-board but on Windows
its ffmpeg children keep going, each still pulling a camera stream). Ended before a new recorder starts."""
import os
import subprocess


def kill_recorders(path_marker):
    """End every ffmpeg.exe whose command line writes under path_marker (e.g. <ring dir>\\r)."""
    if os.name != 'nt' or not path_marker:
        return
    mark = path_marker.replace("'", "''")
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe'\" | "
          "Where-Object { $_.CommandLine -and $_.CommandLine.Contains('%s') } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % mark)
    try:
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps],
                       capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except Exception:       # noqa: BLE001
        pass
