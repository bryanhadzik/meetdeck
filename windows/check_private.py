"""Stop swimmer data (entry files, results files, meet backups, settings) getting into the public repo.
Looks at every file git would publish; run by release.sh and by the pre-commit hook.
  python3 windows/check_private.py"""
import io, re, subprocess, sys, zipfile

# made-up swimmers: allowed
SAMPLES = ("meetboard/samples/",)
FOLDERS = ("_incoming/", "pool-copy/", "pool-backups/", "queue/", "data/", "meets/", ".secrets/")
MEET_FILE = re.compile(r"\.(hy3|cl2|sd3|hyv|mdb|ldb|accdb)$", re.I)
SETTINGS = re.compile(r"(^|/)(settings|bk_[0-9a-f]+|plexbk|hosts)\.json$", re.I)
# a swimmer line from Team Manager / Meet Manager: D1 with an MMDDYYYY birth date, or SDIF D0/D3
D1 = re.compile(rb"^D1[MF].{60,90}(0[1-9]|1[0-2])([0-2][0-9]|3[01])(19|20)[0-9]{2}", re.M)
D0 = re.compile(rb"^D0.{40,60}(0[1-9]|1[0-2])([0-2][0-9]|3[01])(19|20)[0-9]{2}[ 0-9]{2}[MF]", re.M)


def why(name: str, data: bytes) -> str | None:
    if name.startswith(SAMPLES):
        return None
    if name.startswith(FOLDERS):
        return "private folder"
    if MEET_FILE.search(name):
        return "meet file"
    if SETTINGS.search(name):
        return "settings or backup"
    if data[:4] == b"PK\x03\x04" and not name.endswith(".jar"):
        try:
            inside = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            inside = []
        if any(MEET_FILE.search(n) or n.endswith("meta.json") for n in inside):
            return "zip with meet files in it"
    if name.lower().endswith(".json") and data.lstrip().startswith(b'{"format":') and b'"host"' in data[:400]:
        return "MeetDeck backup"
    if not name.endswith(".py") and (D1.search(data) or D0.search(data)):
        return "swimmers' birth dates"
    return None


def check() -> list:
    names = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout.decode().split("\0")
    bad = []
    for n in filter(None, names):
        r = why(n, subprocess.run(["git", "show", ":" + n], capture_output=True).stdout)
        if r:
            bad.append((n, r))
    return bad


if __name__ == "__main__":
    bad = check()
    for n, r in bad:
        print(f"PRIVATE: {n} ({r})")
    if bad:
        print("Not published: swimmer data must not go in the public repo. Take these out (git rm --cached) and try again.")
        sys.exit(1)
