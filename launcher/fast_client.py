"""The Rust client (a separate program, not RuneLite) and the spectator that watches the Bot Arena.

They ship in the hub's fastclient folder; on the developer's PC they're also found where rust-client builds them.
Not installed: the hub works as before, with RuneLite only.

BotScape.exe installs get them with an update, like every file. ensure() looks after the rest, from the same download: a
git clone (no programs in the repo), and a file that was in use during an update.
"""
import hashlib
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

GAME_PORT = 43594
PLAY, WATCH = "osrs-rust.exe", "bot-scape-spectator.exe"
NAME_ARG = re.compile(r'--name (?:"([^"]*)"|(\S+))')


def find(root, name):
    root = Path(root)
    for folder in (root / "fastclient", root / "rust-client" / "target" / "release"):
        if (folder / name).is_file():
            return folder / name
    return None


def ensure(root, manifest_url):
    """Fetches the two programs when they're missing or not the download's newest; the ones that are changed. A client
    that's open keeps running: its file is renamed out of the way (deleted another time)."""
    folder = Path(root) / "fastclient"
    for old in folder.glob("*.old*"):
        try:
            old.unlink()
        except OSError:
            pass   # still running
    ask = lambda url, wait: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "BotScape-hub"}), timeout=wait)
    with ask(manifest_url, 15) as r:
        manifest = json.load(r)
    changed = []
    for f in manifest.get("files", []):
        if f["path"] not in (f"fastclient/{PLAY}", f"fastclient/{WATCH}"):
            continue
        local = Path(root) / f["path"]
        if local.is_file() and local.stat().st_size == f["size"] and _id(local.read_bytes()) == f["id"]:
            continue
        with ask(manifest["base"].rstrip("/") + "/" + f["path"] + "?v=" + urllib.parse.quote(f["id"]), 60) as r:
            data = r.read()
        if _id(data) != f["id"]:
            raise OSError(f"{f['path']} arrived damaged")
        folder.mkdir(parents=True, exist_ok=True)
        part = local.with_name(local.name + ".download")
        part.write_bytes(data)
        if local.exists():
            spare = next(p for p in (local.with_name(f"{local.name}.old{n or ''}") for n in range(100)) if not p.exists())
            local.rename(spare)
        part.rename(local)
        changed.append(local.name)
    return changed


def _id(data):
    """As build_package.manifest writes it."""
    return f"{len(data)}-{hashlib.sha1(data).hexdigest()[:16]}"


def installed(root):
    return {"play": find(root, PLAY) is not None, "watch": find(root, WATCH) is not None}


def start(root, name, server, character="", password="", lent=False):
    """Starts one of the two; an error text, or None. [lent]: a character of the arena's, for one fight."""
    exe = find(root, name)
    if exe is None:
        return "The Rust client isn't installed on this PC."
    args = [str(exe), "--server", server if ":" in server else f"{server}:{GAME_PORT}"]
    env = dict(os.environ)
    if character:
        args += ["--name", character]
    if lent:
        args += ["--lent"]
    if password:
        env["BOTSCAPE_CLIENT_PASSWORD"] = password   # not on the command line, where every program can read it
    try:
        subprocess.Popen(args, cwd=exe.parent, env=env, close_fds=True)
    except OSError as e:
        return f"The Rust client didn't start: {e}"
    return None


def character_of(command):
    m = NAME_ARG.search(command)
    return (m.group(1) or m.group(2)).lower() if m else ""


def in_game(title):
    """Its title says who is in the game ("Bot Scape - Zazu"); at the login screen it's just the program's name."""
    return " - " in title


def bring_up(hwnd):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    h = wintypes.HWND(hwnd)
    if u.IsIconic(h):
        u.ShowWindow(h, 9)
    # Windows lets only the program in front bring another window up: an Alt press and release lifts that lock.
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    u.SetForegroundWindow(h)


def close(pid):
    subprocess.run(["taskkill", "/pid", str(pid), "/f"], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
