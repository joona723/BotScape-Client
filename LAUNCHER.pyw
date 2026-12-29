"""Bot Scape launcher: run scripts on your character and your group members, watch them on the live map.

    pythonw LAUNCHER.pyw [main-character]

A small local web app: this file runs the backend (scripts, output, auto-added members) on
http://127.0.0.1:8090 and opens the interface in its own app window (Edge, no browser bars).
Closing the window stops your scripts and the launcher.

Settings (server address, your main character) live in launcher/settings.json. This is the
players' app; running the game server is done with the host tools (SERVER.bat / STOP.bat).
"""

import ast
import base64
import importlib.util
import json
import os
import secrets
import socket
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UI_DIR = ROOT / "launcher" / "ui"
SETTINGS_FILE = ROOT / "launcher" / "settings.json"
# The host's own hub (next to the server) on 8090; a player install on 8092, so both can run on one PC.
PORT = 8090 if (ROOT / "SERVER.bat").exists() else 8092
# A second hub beside the first (a worktree's preview, ARENA-HUB-PREVIEW.bat): its own port.
PORT = int(os.environ.get("BOTSCAPE_HUB_PORT") or PORT)


def _arg(name, default=None):
    """The value after a command-line flag (e.g. --server 192.168.1.5)."""
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


# Embedded mode: the Zazuosu launcher shows this hub inside its own window. No window of our own,
# sign-in with the player's zazuosu.com account (token in ZAZUOSU_TOKEN), and we exit when the
# launcher does (--parent-pid).
EMBEDDED = "--embedded" in sys.argv
if EMBEDDED:
    PORT = int(_arg("--port", "8091"))
    # Its own settings: the character comes from the zazuosu sign-in, never a local default.
    SETTINGS_FILE = ROOT / "launcher" / "settings-embedded.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LEVELS_PER_CLONE = 100
def member_names(main, count):
    """Names for group members added automatically, after the main character: simba1, simba2, ...
    (the main's name is shortened so each fits the 12-letter limit). User-requested 2026-10-30;
    numbered from 1 since 2026-10-31. Members can be renamed later."""
    for n in range(1, count + 1):
        yield main[:12 - len(str(n))].rstrip() + str(n)
# Players' installs (no SERVER.bat) connect to the hosted server; a PC with the server on it talks to itself.
DEFAULT_SERVER = "127.0.0.1" if (ROOT / "SERVER.bat").exists() else "botscape.zazuosu.com"
DEFAULT_SETTINGS = {"main": "", "server": DEFAULT_SERVER, "auto_clone": False}


# --- settings ------------------------------------------------------------------------------------

def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    if EMBEDDED:
        settings["main"] = ""
    try:
        settings.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        settings["main"] = sys.argv[1].lower()
    if _arg("--server"):
        settings["server"] = _arg("--server")
    return settings


def save_settings(settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")


SETTINGS = load_settings()


def server_host():
    return SETTINGS.get("server") or DEFAULT_SERVER


def gateway_url():
    return f"http://{server_host()}:7780"


def map_url():
    return f"http://{server_host()}:8080"


def is_host():
    """This computer runs the game server (it has it installed and talks to itself)."""
    if EMBEDDED:
        return False  # a player's launcher: always signs in as the player, never as the host
    return (ROOT / "SERVER.bat").exists() and server_host() in ("127.0.0.1", "localhost")


def bot_dir(main=None):
    return ROOT / "bots" / (main or SETTINGS["main"])


def read_env(main=None):
    env = {}
    path = bot_dir(main) / "bot.env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


# --- talking to the server -----------------------------------------------------------------------

ADMIN_KEY_FILE = ROOT / "rsmod" / ".data" / "gateway-admin.key"
AUTH = {"token": None}


ZAZUOSU = {"status": "signed-out", "error": None, "retry_at": 0}
# The zazuosu account's profile (name and picture) for the header's profile button.
PROFILE = {"name": None, "avatar": None}
# User-requested: the hub notices a new Bot Scape version by itself (every 10 minutes) and offers to
# update; BotScape.exe installs it and opens the hub again. Not on the host PC or inside the Zazuosu
# launcher (that one updates the game itself).
UPDATE = {"latest": None}
MANIFEST_URL = "https://zazuosu.com/downloads/botscape/manifest.json"
NEWS_URL = "https://zazuosu.com/osrs/api/news"
NEWS = {"at": 0.0, "posts": []}
NEWS_ADMIN = {"at": 0.0, "value": False}


def website(method, path, body=None, timeout=10):
    """zazuosu.com/osrs's own API, signed in with this hub's zazuosu account (the web page's sign-in)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request("https://zazuosu.com/osrs/" + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-BS-Token": zazuosu_token(),
                                          "User-Agent": "BotScape-hub"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            # The zazuosu sign-in is gone (live server 2026-11-14: the move to Ubuntu brought the accounts from before
            # this sign-in, so News and Forum posts failed with no way to sign in again). Forget it: the page then
            # offers the zazuosu login.
            forget_zazuosu_token(zazuosu_token())
            return {"error": "Your zazuosu sign-in has expired: sign in again to post.", "status": 401}
        try:
            return json.loads(e.read() or b"{}") | {"status": e.code}
        except ValueError:
            return {"error": f"The website said {e.code}."}


UPDATING = {"at": 0.0, "value": False}
# The website's list of Bot Scape's parts, online or not (game, bots & hub, sign-in, live map, website), from its status
# (web_portal.py service_parts). User-asked 2026-12-06: the hub tells which parts are online, like the website.
PARTS = {"value": None, "siteDown": False}


def note_parts(st):
    """Keeps the parts list from a website status answer (st), or None: the website didn't answer."""
    if st is None:
        PARTS["siteDown"] = True
        return
    PARTS["siteDown"] = False
    if isinstance(st.get("parts"), list):
        PARTS["value"] = st["parts"]


def hub_parts():
    return {"parts": PARTS["value"], "siteDown": PARTS["siteDown"]}


def server_updating():
    """While the game server doesn't answer: is it updating, and how far (the website reads the server PC's
    update log: {elapsed, expected, left, phase}), asked at most every 15 s. User-requested: the hub shows the
    same server status as the web page."""
    if time.time() - UPDATING["at"] > 15:
        UPDATING["at"] = time.time()
        try:
            # 10 s: the website waits up to 2 s on the stopping game; 5 s left the hub on "Server offline" mid-update (2026-12-06).
            st = http("GET", "https://zazuosu.com/osrs/api/status", timeout=10, auth=False) or {}
            note_parts(st)
            UPDATING["value"] = st.get("updating") or False
            UPDATING["online"] = st.get("online") is True
            # Why it's down when it isn't an update (starting, stuck, offline for N min): the website's down_reason().
            UPDATING["down"] = st.get("down") if st.get("online") is False else None
        except Exception:  # noqa: BLE001 - the website is down too: plain offline
            note_parts(None)
            UPDATING["down"] = None
            # ...unless it said "updating" under 2 min ago: one slow answer mid-update flipped the hub to "Server
            # offline" (user-reported 2026-12-06). The website itself restarts for a few seconds on some pushes.
            if not (UPDATING["value"] and time.time() - UPDATING.get("seen", 0) < 120):
                UPDATING["value"] = False
            UPDATING["online"] = False
            return UPDATING["value"]
        if UPDATING["value"]:
            UPDATING["seen"] = time.time()
    return UPDATING["value"]


COMING = {"at": 0.0, "value": False}


def update_coming():
    """While the game server answers: is an update being built ({left, down} seconds, from the website's status, which
    reads the server PC's update marker), asked at most every 30 s. User-asked 2026-12-06: the hub tells players before
    the game restarts for an update, like the web page."""
    if time.time() - COMING["at"] > 30:
        COMING["at"] = time.time()
        try:
            st = http("GET", "https://zazuosu.com/osrs/api/status", timeout=10, auth=False) or {}
            note_parts(st)
            COMING["value"] = st.get("updateComing") or False
            COMING["updating"] = st.get("updating") or False
        except Exception:  # noqa: BLE001 - the website is down: nothing to say
            note_parts(None)
            COMING["value"] = False
            COMING["updating"] = False
    return COMING["value"]


def updating_while_online():
    """The website's "updating" while the game still answers (it's saving everyone before the update's restart), from the
    last update_coming() call: the pill says updating then, not online."""
    return COMING.get("updating") or False


def server_up_elsewhere():
    """Whether the website (next to the game server) sees the server up, from the last server_updating() call. Forum-
    reported 2026-12-03: the hub said 'Server offline' and covered the screen while players could log in and play: their
    PC didn't reach the server's hub port (7780) in time, or at all, but the server was up."""
    return bool(UPDATING.get("online"))


def news_admin():
    """User-requested: news admins write and edit the News from the hub too (asked every 5 minutes)."""
    if time.time() - NEWS_ADMIN["at"] > 300 and zazuosu_token():
        NEWS_ADMIN["at"] = time.time()
        try:
            me = website("GET", "api/me", timeout=8)
            if me.get("error"):
                # The website couldn't tell (the game server restarting, say): keep the last answer and ask again
                # in a minute, not in 5 (user-reported 2026-11-12: the News editor vanished during a restart).
                NEWS_ADMIN["at"] = time.time() - 240
            else:
                NEWS_ADMIN["value"] = bool(me.get("newsAdmin"))
        except Exception:  # noqa: BLE001 - offline: as before
            pass
    return NEWS_ADMIN["value"]


def post_news(body):
    """A new post, an edit or a delete, sent to the website (its own admin check decides)."""
    answer = website("POST", "api/news", {k: body[k] for k in ("id", "title", "body", "level", "delete") if k in body})
    if answer.get("error"):
        return answer["error"]
    NEWS["at"] = 0.0   # read them again
    return None


HUB_VERSION = {}


def hub_version():
    """This hub's version for the server's login log: the package's version.txt, a git clone's commit ("git 1a2b3c4"),
    else "dev" (a development folder)."""
    if "v" not in HUB_VERSION or time.time() - HUB_VERSION.get("at", 0) > 60:
        HUB_VERSION["v"] = installed_version() or "dev"
        HUB_VERSION["at"] = time.time()
    return HUB_VERSION["v"]


def installed_version():
    # A git clone of BotScape-Client runs GitHub's files (Open-HUB.bat resets them to main); a version.txt there is
    # BotScape.exe's from installing Python once, not what runs (user-reported 2026-12-03: the hub said 2026.12.03.1449
    # and "up to date" while running the 2026-11-23 files). Its commit, read from .git (no git process every refresh).
    if git_clone():
        try:
            head = (ROOT / ".git" / "HEAD").read_text(encoding="utf-8").strip()
            if head.startswith("ref: "):
                ref = head[5:]
                f = ROOT / ".git" / ref
                if f.exists():
                    head = f.read_text(encoding="utf-8").strip()
                else:
                    packed = (ROOT / ".git" / "packed-refs").read_text(encoding="utf-8")
                    head = next((l.split()[0] for l in packed.splitlines() if l.endswith(" " + ref)), "")
            if head:
                return "git-" + head[:7]
        except OSError:
            pass
    try:
        return (ROOT / "version.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return None


def git_clone():
    """A git clone of the public BotScape-Client repo (not a development folder): it updates with git pull, from
    GitHub, never through BotScape.exe (user-requested 2026-11-13)."""
    return (ROOT / ".git").exists() and not (ROOT / "SERVER.bat").exists()


def git(*args, timeout=60):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def git_check_update():
    """New commits on GitHub's main that this clone doesn't have: UPDATE["latest"] = the newest one's short id."""
    try:
        if git("fetch", "-q", "origin", "main", timeout=60).returncode:
            return "Couldn't reach GitHub to check for updates."
        behind = git("rev-list", "--count", "HEAD..origin/main").stdout.strip()
        newest = git("rev-parse", "--short", "origin/main").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "Couldn't run git to check for updates (is Git installed?)."
    UPDATE["latest"] = newest if behind.isdigit() and int(behind) > 0 else None
    return None


def check_update(_body=None):
    """Asks zazuosu.com for the newest version (a git clone: GitHub); an error text if it can't be reached."""
    if git_clone():
        return git_check_update()
    try:
        req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "BotScape-hub"})
        with urllib.request.urlopen(req, timeout=15) as r:
            latest = json.load(r).get("version")
    except Exception:
        return "Couldn't reach zazuosu.com to check for updates."
    UPDATE["latest"] = latest if latest and latest != installed_version() else None
    return None


AUTO_UPDATE_DELAY = 30   # seconds between finding a new version and installing it


def update_check_loop():
    """User-requested: updates are applied by themselves. Every 2 minutes it asks for a new version;
    when there is one it counts down 30 seconds (shown on the update button) and installs it
    (running scripts carry over, game clients reopen)."""
    while True:
        check_update()
        report_failed_update()
        if UPDATE["latest"] and recently_tried(UPDATE["latest"]):
            # The updater already ran for this version and we're still on the old one: it failed. No new attempt for
            # a while (user-reported 2026-11-13: Open-HUB.bat looped update -> "Couldn't check for updates" -> update);
            # the Update button still tries at once.
            time.sleep(120)
            continue
        if UPDATE["latest"]:
            UPDATE["applyAt"] = UPDATE.get("applyAt") or time.time() + AUTO_UPDATE_DELAY
            while time.time() < UPDATE["applyAt"]:
                time.sleep(1)
            if not update_now({}):
                return          # the hub closes for the update
            UPDATE["applyAt"] = None
        time.sleep(120)


def player_install():
    """An installed copy of Bot Scape (BotScape.exe updates it). A development folder (it has the server's SERVER.bat)
    never updates: its files come from the developer. A git clone updates itself with git pull (git_clone)."""
    return (ROOT / "BotScape.exe").exists() and not (ROOT / "SERVER.bat").exists() and not git_clone()


UPDATE_ATTEMPT_FILE = ROOT / "launcher" / "update-attempt.json"


def recently_tried(version):
    """The updater was started for [version] in the last 30 minutes (and we're still not on it)."""
    try:
        tried = json.loads(UPDATE_ATTEMPT_FILE.read_text(encoding="utf-8"))
        return tried.get("version") == version and time.time() - tried.get("at", 0) < 30 * 60
    except (OSError, ValueError):
        return False


UPDATE_ERROR_LOG = ROOT / "launcher" / "update-error.log"


def report_failed_update():
    """The hub was closed for an update but opened again on the old version: BotScape.exe didn't finish it. Its error
    (launcher/update-error.log) is shown on the Update button and sent once to the website's log (the server's
    .data/reports/hub-updates.log). User-reported 2026-11-21: a player clicked Update five times, each time the
    hub came back on the old version with no sign of why."""
    try:
        tried = json.loads(UPDATE_ATTEMPT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not tried.get("version") or tried.get("version") == installed_version():
        UPDATE["failed"] = None
        return
    errors = []
    try:
        for line in UPDATE_ERROR_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]:
            try:
                when = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            if when >= tried.get("at", 0) - 5:
                errors.append(line[19:].strip())
    except OSError:
        pass
    UPDATE["failed"] = errors[-1] if errors else "BotScape.exe didn't finish the update (it logged no error)."
    if tried.get("reported") or not zazuosu_token():
        return
    answer = website("POST", "api/update-report", {
        "version": tried.get("version"), "installed": installed_version(), "tries": tried.get("tries", 1),
        "errors": [e[:500] for e in errors[-10:]], "folder": str(ROOT)[:200]}, timeout=10)
    if not answer.get("error"):
        tried["reported"] = True
        try:
            UPDATE_ATTEMPT_FILE.write_text(json.dumps(tried), encoding="utf-8")
        except OSError:
            pass


def scripts_to_carry_on():
    """The scripts an update brings back in the new hub: the running ones and the ones still waiting to come back after
    a server restart. Only the running ones were kept: pigeonscape's Air Runecrafters, waiting after the 2026-12-09
    00:12 server update, were dropped for good when the hub updated itself at 00:22."""
    with RUNNER.lock:
        waiting = {who: script for who, script in RUNNER.resume.items() if script}
    running = {who: RUNNER.scripts.get(who) for who in RUNNER.running()}
    return {**waiting, **{who: script for who, script in running.items() if script}}


def git_update_now():
    """A git clone: fetch + match GitHub's main, then this hub restarts on the new files (scripts carry on, clients stay)."""
    # The tracked files are all ours (a player's own scripts live in bots/, which git ignores), and the script sync
    # rewrites scripts/botscape: match GitHub exactly instead of merging, so a synced script can never end up with
    # conflict markers. Untracked and ignored files (bots/, runtime/, settings) are never touched.
    try:
        pulled = git("fetch", "-q", "origin", "main", timeout=180)
        if not pulled.returncode:
            pulled = git("reset", "-q", "--hard", "origin/main")
    except (OSError, subprocess.SubprocessError) as e:
        return f"Couldn't run git: {e}"
    if pulled.returncode:
        why = (pulled.stderr or pulled.stdout).strip().splitlines()
        return "The update from GitHub didn't work" + (f": {why[-1]}" if why else "") + " (run git pull in the folder yourself)."
    scripts = scripts_to_carry_on()
    RUNNER.stop_all()
    try:
        REOPEN_FILE.write_text(json.dumps({"clients": [], "scripts": scripts}), encoding="utf-8")
    except OSError:
        pass
    # The new hub starts once this one has let go of its port and window.
    restart = "import subprocess, sys, time; time.sleep(3); subprocess.Popen(sys.argv[1:])"
    subprocess.Popen([sys.executable, "-c", restart, sys.executable, str(ROOT / "LAUNCHER.pyw")] + sys.argv[1:],
                     cwd=ROOT, creationflags=NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0))
    close_launcher_windows()
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return None


def update_now(_body):
    """Close this hub (scripts stop) and let BotScape.exe install the update and reopen it (a git clone: git pull)."""
    if git_clone():
        return git_update_now()
    if not player_install():
        return "This is a development folder: it doesn't update itself."
    stub = ROOT / "BotScape.exe"
    if not stub.exists():
        return "BotScape.exe is missing: reinstall Bot Scape."
    scripts = scripts_to_carry_on()
    RUNNER.stop_all()
    # The game clients get the new client too: close them now, reopen them after the update; the
    # scripts that were running carry on in the new version.
    reopen = close_game_clients()
    try:
        REOPEN_FILE.write_text(json.dumps({"clients": reopen, "scripts": scripts}), encoding="utf-8")
    except OSError:
        pass
    try:
        try:
            before = json.loads(UPDATE_ATTEMPT_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            before = {}
        tries = before.get("tries", 1) + 1 if before.get("version") == UPDATE.get("latest") else 1
        UPDATE_ATTEMPT_FILE.write_text(json.dumps({"version": UPDATE.get("latest"), "at": time.time(), "tries": tries}), encoding="utf-8")
    except OSError:
        pass
    subprocess.Popen([str(stub)] + [a for a in sys.argv[1:]], cwd=ROOT)
    close_launcher_windows()
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return None


REOPEN_FILE = ROOT / "launcher" / "reopen-clients.json"


def close_game_clients():
    """Closes this install's Bot Scape game clients; returns who they were logged in as."""
    query = ("Get-CimInstance Win32_Process -Filter \"Name='javaw.exe' or Name='java.exe'\" | "
             "? { $_.CommandLine -like '*botscape.root=" + str(ROOT).replace("'", "''") + "*' } | "
             "% { $_.CommandLine + '|' + $_.ProcessId }")
    names = []
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-c", query], capture_output=True, text=True,
                             timeout=20, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return names
    for line in out.splitlines():
        command, _, pid = line.rpartition("|")
        m = re.search(r"-Dbotscape\.login=([^\s\"]*)", command)
        # The Arena's spectator client closes too but isn't reopened: its watch login's password comes with a Watch
        # click, so reopened it sat at the login screen (user-reported 2026-12-21). Watch opens a new one.
        if SPECTATOR_HOME.name not in command:
            names.append(m.group(1) if m else "")
        if pid.strip().isdigit():
            # /t: the scripts the client started go too (it picks them up again when it reopens).
            subprocess.run(["taskkill", "/pid", pid.strip(), "/t", "/f"], capture_output=True, creationflags=NO_WINDOW)
    return names


def reopen_game_clients():
    """After an update: open the game clients the update closed (as the same characters)."""
    try:
        names = json.loads(REOPEN_FILE.read_text(encoding="utf-8"))
        REOPEN_FILE.unlink()
    except (OSError, ValueError):
        return
    clients = names.get("clients", []) if isinstance(names, dict) else names
    scripts = names.get("scripts", {}) if isinstance(names, dict) else {}
    for name in clients:
        open_client(name or None)
    if scripts:
        with RUNNER.lock:
            RUNNER.resume.update({who: script for who, script in scripts.items() if script})


def close_launcher_windows():
    # The Edge window, and the hub's own window in BotScape.exe (--hub-host: its WebView2 files would stay locked for
    # the update).
    query = ("Get-CimInstance Win32_Process | ? { ($_.Name -eq 'msedge.exe' -and $_.CommandLine -like '*.launcher-window*') -or "
             "($_.Name -eq 'BotScape.exe' -and $_.CommandLine -like '*--hub-host*') } | % { Stop-Process -Id $_.ProcessId -Force }")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-c", query], creationflags=NO_WINDOW)
    except OSError:
        pass
ZAZUOSU_WEB = os.environ.get("BOTSCAPE_ZAZUOSU_URL", "https://zazuosu.com").rstrip("/")


# Signed in from the hub's own window (not through the Zazuosu launcher): the zazuosu session.
ZAZUOSU_SESSION_FILE = ROOT / "launcher" / "zazuosu-session.txt"

# Item pictures (user-asked 2026-12-20: from the Bot Scape server, not the wiki and RuneLite): the website serves the ones
# stored on the server (tools/item_icons.py, web_portal.py's /api/item-icon); the hub keeps each one it was shown here.
ITEM_ICON_DIR = ROOT / "launcher" / "item-icons"
_item_icon_counts = {"at": 0.0, "map": None}
_item_icon_misses = set()
CLOG_CATEGORIES = {"at": 0.0, "body": b""}   # the collection log's entries (GET /api/clog-categories)


def _item_icon_get(path):
    req = urllib.request.Request(f"{ZAZUOSU_WEB}/osrs/api/item-icon/{path}", headers={"User-Agent": "BotScape hub"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def item_icon(item, n=1):
    """The picture of item [item] in a stack of [n] (coins piles, rune stacks): PNG bytes, or None (the page falls back
    to the wiki)."""
    now = time.time()
    if _item_icon_counts["map"] is None or now - _item_icon_counts["at"] > 6 * 3600:
        try:
            _item_icon_counts["map"] = json.loads(_item_icon_get("counts.json"))
            _item_icon_counts["at"] = now
        except (OSError, ValueError):
            if _item_icon_counts["map"] is None:
                _item_icon_counts["map"] = {}
            _item_icon_counts["at"] = now - 6 * 3600 + 300   # the server unreachable: asked again in 5 minutes
    # The stack's own picture, kept by its id; asked as the base item and stack size, so the website can answer a stack
    # picture it lacks (javelin-head stacks) with the nearest one it has.
    base = item
    for count, variant in _item_icon_counts["map"].get(str(item), []):
        if n >= count:
            item = variant
    f = ITEM_ICON_DIR / f"{item}.png"
    try:
        return f.read_bytes()
    except OSError:
        pass
    if item in _item_icon_misses:
        return None
    try:
        body = _item_icon_get(f"{base}.png?n={n}" if base != item else f"{item}.png")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            _item_icon_misses.add(item)
        return None
    except OSError:
        return None
    if not body.startswith(b"\x89PNG"):
        return None
    try:
        ITEM_ICON_DIR.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(body)
        tmp.replace(f)
    except OSError:
        pass
    return body


# The wiki's other pictures (user-asked 2026-12-22): skill icons, coin piles, the Hall of Fame's. The website keeps them
# (web_portal.py's /api/wiki-icon); the hub asks it and keeps each one here. The page asks the wiki itself only when this fails.
WIKI_ICON_DIR = ROOT / "launcher" / "wiki-icons"
_wiki_icon_misses = {}


def wiki_icon(name):
    """The wiki picture called [name] (as in its address, without .png): PNG bytes, or None."""
    if not re.match(r"^[A-Za-z0-9_()'.,!&+%-]{1,160}$", name) or ".." in name:
        return None
    f = WIKI_ICON_DIR / (name.replace("%", "~") + ".png")
    try:
        return f.read_bytes()
    except OSError:
        pass
    if time.time() - _wiki_icon_misses.get(name, 0) < 3600:
        return None
    try:
        req = urllib.request.Request(f"{ZAZUOSU_WEB}/osrs/api/wiki-icon/{name}.png", headers={"User-Agent": "BotScape hub"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read()
    except (OSError, ValueError):
        _wiki_icon_misses[name] = time.time()
        return None
    if not body.startswith(b"\x89PNG"):
        return None
    try:
        WIKI_ICON_DIR.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(body)
        tmp.replace(f)
    except OSError:
        pass
    return body


# zazuosu.com turned these down (401): never sent again, so the hub asks for a new sign-in. A token given by the
# Zazuosu launcher (ZAZUOSU_TOKEN / the argument) can't be forgotten any other way (user-reported 2026-12-10: some
# players couldn't change their profile picture and were never asked to sign in again).
EXPIRED_TOKENS = set()


def zazuosu_token():
    for token in (os.environ.get("ZAZUOSU_TOKEN", ""), ZAZUOSU_ARG, ZAZUOSU.get("token")):
        if token and token not in EXPIRED_TOKENS:
            return token
    if ZAZUOSU_SESSION_FILE.exists():
        token = ZAZUOSU_SESSION_FILE.read_text(encoding="utf-8").strip()
        if token and token not in EXPIRED_TOKENS:
            return token
    return ""


def forget_zazuosu_token(token):
    """zazuosu.com said the sign-in is gone: forget it, so the page offers the zazuosu login."""
    if token:
        EXPIRED_TOKENS.add(token)
    ZAZUOSU["token"] = None
    try:
        ZAZUOSU_SESSION_FILE.unlink()
    except OSError:
        pass


def zazuosu_login(body):
    """User-requested: logged out, the hub asks for your zazuosu account (Log in or Create account,
    the same accounts as zazuosu.com and the Zazuosu launcher), then connects your character."""
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    if not username or not password:
        return "Enter your zazuosu username and password."
    if body.get("register") and len(username) > 12:   # the character's name in the game (user-asked 2026-12-24)
        return "A username can be 12 characters at most: it is your character's name in the game."
    route = "/register" if body.get("register") else "/login"
    req = urllib.request.Request(ZAZUOSU_WEB + route, method="POST",
                                 data=json.dumps({"username": username, "password": password}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "BotScape-hub"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            result = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            result = json.loads(e.read() or b"{}")
        except ValueError:
            result = {}
        return result.get("error") or f"zazuosu.com said no ({e.code})."
    except Exception:
        return "Couldn't reach zazuosu.com."
    token = result.get("token")
    if not token:
        return result.get("error") or "zazuosu.com didn't sign you in."
    ZAZUOSU_SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    ZAZUOSU_SESSION_FILE.write_text(token, encoding="utf-8")
    ZAZUOSU.update(token=token, retry_at=0)
    if body.get("websiteOnly"):
        # Only the website's sign-in (News and Forum posts): the game character and its password stay as they are.
        NEWS["at"] = 0.0
        threading.Thread(target=load_profile, daemon=True).start()
        return None
    if not zazuosu_sign_in():
        # Signed in to zazuosu; the character connects once the Bot Scape server answers.
        return None
    return None


def load_profile():
    """The zazuosu account's name and profile picture (GET /whoami with the launcher's token)."""
    token = zazuosu_token()
    if not token:
        return
    try:
        req = urllib.request.Request(ZAZUOSU_WEB + "/whoami", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=5) as resp:
            me = json.loads(resp.read() or b"{}")
    except Exception:
        return
    avatar = me.get("avatarUrl")
    PROFILE.update(name=me.get("username"), avatar=(ZAZUOSU_WEB + avatar) if avatar and avatar.startswith("/") else avatar)


def set_avatar(body):
    """User-requested: change the zazuosu profile picture from the hub (the page crops it to a 256 px JPEG)."""
    token = zazuosu_token()
    if not token:
        return "Sign in with zazuosu to have a profile picture."
    image = str(body.get("image") or "")
    if not image:
        return "No picture picked."
    try:
        req = urllib.request.Request(ZAZUOSU_WEB + "/profile/avatar", method="POST",
                                     data=json.dumps({"mimeType": "image/jpeg", "imageBase64": image}).encode(),
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            # "Login required.": the saved sign-in is gone. Before, the hub only showed that and kept sending it.
            forget_zazuosu_token(token)
            return "Your zazuosu sign-in has expired: sign in again, then pick your picture again."
        try:
            return json.loads(e.read() or b"{}").get("error") or f"zazuosu.com said {e.code}"
        except ValueError:
            return f"zazuosu.com said {e.code}"
    except Exception:
        return "Couldn't reach zazuosu.com."
    load_profile()
    return None


def account_settings(body):
    """Account Settings (user-asked 2026-12-24): the zazuosu account's email and password, asked from zazuosu.com with the
    hub's sign-in. Returns the answer for the page: {ok, ...} or {ok: False, error}."""
    route, send = str(body.get("route") or ""), body.get("body")
    if route not in ("security", "email", "email/remove", "password"):
        return {"ok": False, "error": "Unknown setting."}
    token = zazuosu_token()
    if not token:
        return {"ok": False, "error": "Sign in with zazuosu first."}
    req = urllib.request.Request(ZAZUOSU_WEB + "/account/" + route, method="GET" if route == "security" else "POST",
                                 data=None if route == "security" else json.dumps(send or {}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": "BotScape-hub"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            out = json.loads(resp.read() or b"{}")
        return dict(out, ok=True) if out.get("username") else {"ok": False, "error": "Account Settings isn't available right now. Try again later."}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            forget_zazuosu_token(token)
            return {"ok": False, "error": "Your zazuosu sign-in has expired. Sign in again."}
        try:
            error = json.loads(e.read() or b"{}").get("error")
        except ValueError:
            error = None
        return {"ok": False, "error": error or "Account Settings isn't available right now. Try again later."}
    except Exception:  # noqa: BLE001 (offline, a time-out, an answer that isn't JSON)
        return {"ok": False, "error": "Couldn't reach zazuosu.com."}


def logout():
    """Log out of Bot Scape here: forget the session (and, as a zazuosu player, the zazuosu sign-in;
    the Zazuosu launcher then asks for it again). A local account goes back to the account setup."""
    RUNNER.stop_all()
    AUTH["token"] = None
    if EMBEDDED:
        token = zazuosu_token()
        if token:
            try:
                req = urllib.request.Request(ZAZUOSU_WEB + "/logout", data=b"{}", method="POST",
                                             headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=5).close()
            except Exception:
                pass
        ZAZUOSU.update(status="signed-out", error="You logged out.")
        threading.Timer(1.0, lambda: os._exit(0)).start()
        return None
    SETTINGS["main"] = ""
    save_settings(SETTINGS)
    PROFILE.update(name=None, avatar=None)
    # A zazuosu sign-in made in the hub's own window is forgotten too.
    ZAZUOSU.update(token=None, status="signed-out", error=None)
    try:
        ZAZUOSU_SESSION_FILE.unlink()
    except OSError:
        pass
    return None
# The Zazuosu launcher starts Bot Scape with --authtoken=<the player's zazuosu session>.
ZAZUOSU_ARG = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--authtoken=")), "")


def zazuosu_sign_in():
    """Embedded mode: sign in with the player's zazuosu.com account (the launcher's token). The
    server names their character after their zazuosu username and gives a fresh password, which the
    game client and scripts use (bots/<name>/bot.env)."""
    if time.time() < ZAZUOSU.get("retry_at", 0):
        return False
    ZAZUOSU["retry_at"] = time.time() + 15
    token = zazuosu_token()
    if not token:
        ZAZUOSU.update(status="error", error="The launcher didn't pass a zazuosu sign-in.")
        return False
    result = http("POST", gateway_url() + "/auth/zazuosu", {"token": token}, timeout=40, auth=False)
    if not result or not result.get("token"):
        ZAZUOSU.update(status="error", error=(result or {}).get("error") or "The Bot Scape server is offline.")
        if not EMBEDDED and "sign-in has expired" in ZAZUOSU["error"] and zazuosu_says_no(token):
            forget_zazuosu_token(token)   # the page offers the zazuosu login
        return False
    name = result["name"]
    REFUSED.clear()
    folder = bot_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bot.env").write_text(f"BOT_USERNAME={name}" + chr(10) + f"PASSWORD={result['password']}" + chr(10), encoding="utf-8")
    SETTINGS["main"] = SETTINGS["zazuosuMain"] = name
    save_settings(SETTINGS)
    AUTH["token"] = result["token"]
    ZAZUOSU.update(status="signed-in", error=None)
    threading.Thread(target=load_profile, daemon=True).start()
    return True


# The saved game password the server refused: {"main", "password", "at"}. The server gives a character a new one when its
# zazuosu password is changed or reset (2026-12-24): the hub kept trying the old one, and never offered to sign in.
REFUSED = {}


def zazuosu_says_no(token):
    """Is this zazuosu sign-in really over? Only the site's own 401 says so (it may be down or restarting)."""
    try:
        req = urllib.request.Request(ZAZUOSU_WEB + "/whoami", headers={"Authorization": "Bearer " + token, "User-Agent": "BotScape-hub"})
        with urllib.request.urlopen(req, timeout=8):
            return False
    except urllib.error.HTTPError as e:
        return e.code == 401
    except Exception:  # noqa: BLE001
        return False


def password_refused():
    """The server refused the saved password of the character in use (asked again after 5 minutes)."""
    return (bool(REFUSED) and REFUSED["main"] == SETTINGS["main"] and REFUSED["password"] == read_env().get("PASSWORD")
            and time.time() - REFUSED["at"] < 300)


def zazuosu_owns_main():
    """Is the character in use the signed-in zazuosu account's own? (Its website sign-in can go with another one.)"""
    main = SETTINGS["main"].lower()
    return bool(zazuosu_token()) and main in (str(SETTINGS.get("zazuosuMain") or "").lower(), str(PROFILE["name"] or "").lower())


def auth_headers():
    """The host uses the server's admin key; a player signs in with their own character."""
    if is_host() and ADMIN_KEY_FILE.exists():
        return {"X-Admin-Key": ADMIN_KEY_FILE.read_text().strip()}
    if EMBEDDED:
        # Only ever as the zazuosu account's own character.
        if not AUTH["token"] and not zazuosu_sign_in():
            return {}
        return {"Authorization": "Bearer " + AUTH["token"]}
    if not AUTH["token"]:
        password = read_env().get("PASSWORD")
        if password and not password_refused():
            result = http("POST", gateway_url() + "/auth", {"name": SETTINGS["main"], "password": password},
                          auth=False)
            AUTH["token"] = (result or {}).get("token")
            if (result or {}).get("error") == "Wrong character name or password.":
                REFUSED.update(main=SETTINGS["main"], password=password, at=time.time())
        if not AUTH["token"] and password_refused() and zazuosu_owns_main():
            zazuosu_sign_in()   # fetches the new password
    return {"Authorization": "Bearer " + AUTH["token"]} if AUTH["token"] else {}


PUBLIC_GATEWAY = "http://botscape.zazuosu.com:7780"
SECURE_GATE = "https://zazuosu.com/osrs/gw"
HTTP_CONNS = threading.local()   # per thread: (scheme, host) -> a kept-alive connection


SECRET_PATHS = re.compile(r"/(auth|auth/zazuosu|bots/[^/]+/(login|serverbot))")   # they carry a password, or answer with one


def secure_send(url, data, headers, timeout):
    """A POST with a password in it, to the public server: over HTTPS through zazuosu.com/osrs/gw (security scan 2026-12-29:
    it went readable to port 7780). (status, body), or None when it isn't for that server or the website can't pass it on
    (down, or an older one): the caller then asks the gateway itself, so a website problem never locks anyone out."""
    if not url.startswith(PUBLIC_GATEWAY + "/"):
        return None
    path = url[len(PUBLIC_GATEWAY):]
    # Cloudflare refuses Python's own name.
    req = urllib.request.Request(SECURE_GATE + path, data, {**headers, "User-Agent": "BotScape"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=max(timeout, 10)) as r:
            return (r.status, r.read()) if r.headers.get("X-BS-Gateway") else None
    except urllib.error.HTTPError as e:
        return (e.code, e.read()) if e.headers.get("X-BS-Gateway") else None
    except urllib.error.URLError:   # never connected
        return None
    except OSError:   # sent, no answer: a sign-in can be asked again, a start may have happened
        if path.startswith("/auth"):
            return None
        raise


def http_send(method, url, data, headers, timeout):
    """(status, body) over a kept-alive connection per thread and server. User-reported: WMI Provider Host took the
    server PC's CPU walking ~11,000 closed connections; urllib opened (and closed) one for every request."""
    import http.client
    parts = urllib.parse.urlsplit(url)
    if method == "POST" and SECRET_PATHS.fullmatch(parts.path):
        sent = secure_send(url, data, headers, timeout)
        if sent:
            return sent
    conns = HTTP_CONNS.__dict__.setdefault("by_host", {})
    key = (parts.scheme, parts.netloc)
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    for attempt in range(2):
        conn = conns.get(key)
        if conn is None:
            kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            conn = conns[key] = kind(parts.netloc, timeout=timeout)
        reused = conn.sock is not None
        conn.timeout = timeout
        if reused:
            conn.sock.settimeout(timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.will_close:
                conn.close()
            return resp.status, body
        except (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            conn.close()
            conns.pop(key, None)
            if not reused or attempt:   # only a stale kept-alive connection is worth one more try
                raise urllib.error.URLError("connection closed") from None
        except BaseException:
            conn.close()
            conns.pop(key, None)
            raise


def http(method, url, body=None, timeout=5, auth=True, _retry=True):
    data = None if body is None else json.dumps(body).encode()
    # The server's login log (user-requested): "hub" and its version (the monitor's Logins, user-asked 2026-12-03).
    headers = {"Content-Type": "application/json", "X-BotScape-Via": "hub", "X-BotScape-Hub": hub_version()}
    # The map service asks for the same sign-in (it believes reports and stops for your own characters only).
    signed = auth and url.startswith((gateway_url() + "/", map_url() + "/"))
    if signed:
        headers.update(auth_headers())
    status, raw = http_send(method, url, data, headers, timeout)
    if status >= 400:
        if status == 401 and signed and _retry and AUTH["token"]:
            # The server restarted (an update) and forgot our sign-in: sign in again.
            AUTH["token"] = None
            return http(method, url, body, timeout, auth, _retry=False)
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {"error": f"HTTP {status}"}
    return json.loads(raw or b"null")


def gw(method, path, body=None, timeout=5):
    return http(method, gateway_url() + path, body, timeout)


# --- scripts -------------------------------------------------------------------------------------

SKILL_WORDS = ["agility", "attack", "construction", "cooking", "crafting", "defence", "farming", "firemaking",
               "fishing", "fletching", "herblore", "hitpoints", "hunter", "magic", "mining", "prayer", "ranged",
               "runecrafting", "slayer", "smithing", "strength", "thieving", "woodcutting"]
SKILL_ALIASES = {"chop": "woodcutting", "mine": "mining", "thieve": "thieving", "fighter": "attack",
                 "quest": "quest", "jewellery": "crafting", "gear": "defence", "upgrade": "defence"}


def script_skill(name):
    low = name.lower()
    for skill in SKILL_WORDS:
        if skill in low:
            return skill
    for word, skill in SKILL_ALIASES.items():
        if word in low:
            return skill
    return None


SERVER_CATALOG_CACHE = {}


def server_catalog():
    """User-asked 2026-12-03: the Bot Scape scripts that run on the game server (.kt) have no Python file any more
    (moved to scripts/botscape-python-backup): server_scripts.json lists them, with their descriptions and options."""
    f = ROOT / "scripts" / "botscape" / "server_scripts.json"
    try:
        mtime = f.stat().st_mtime
        if SERVER_CATALOG_CACHE.get("mtime") != mtime:
            SERVER_CATALOG_CACHE.update(mtime=mtime, data=json.loads(f.read_text(encoding="utf-8")))
        return SERVER_CATALOG_CACHE["data"]
    except (OSError, ValueError):
        return {}


def catalogued(path):
    """A Bot Scape script listed in server_scripts.json and not on disk: its entry, else None."""
    if path is None or path.exists() or path.parent.resolve() != PACKAGED_SCRIPTS.resolve():
        return None
    return server_catalog().get(path.stem)


def describe(path):
    """First line of the script's docstring."""
    if (c := catalogued(path)) is not None:
        return c.get("line") or ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r'^\s*(?:"""|\'\'\')\s*(.+?)$', text, re.M)
    if not match:
        return ""
    line = match.group(1).strip().rstrip('"').strip()
    return line[:180]


PACKAGED_SCRIPTS = ROOT / "scripts" / "botscape"   # ship with Bot Scape (updated with the game)


def script_entries(folder, source):
    entries = []
    if folder.is_dir():
        paths = list(folder.glob("*.py"))
        # The server scripts with no Python file (server_scripts.json), Bot Scape's own folder only.
        if source == "botscape":
            paths += [folder / f"{n}.py" for n in server_catalog() if not (folder / f"{n}.py").exists()]
        for path in sorted(paths, key=lambda p: p.stem.lower()):
            if path.name.startswith("_") or path.name == "rs.py":
                continue
            entries.append({"id": f"{source}/{path.name}", "name": path.stem, "file": path.name,
                            "source": source, "description": describe(path), "skill": script_skill(path.stem),
                            "options": script_options(path), "icon": script_icon(path),
                            **({"serverOnly": True} if catalogued(path) is not None else {})})
    return entries


OPTIONS_CACHE = {}   # path -> (mtime, declared options)


def declared_options(path):
    """A script's OPTIONS = {"name": ("label", default), ...} (read without running it)."""
    if (c := catalogued(path)) is not None:
        return list(c.get("options") or [])
    mtime = path.stat().st_mtime
    cached = OPTIONS_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    found = []
    try:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "OPTIONS" for t in node.targets):
                for name, (label, default) in ast.literal_eval(node.value).items():
                    kind = "bool" if isinstance(default, bool) else "int"
                    found.append({"key": str(name), "label": str(label), "type": kind,
                                  "default": bool(default) if kind == "bool" else int(default)})
    except (SyntaxError, ValueError, TypeError, OSError):
        found = []
    OPTIONS_CACHE[path] = (mtime, found)
    return found


def script_icon(path):
    """A script's ICON = "botscape" (the Bot Scape emblem: a Bot Scape original) or a skill's name."""
    if (c := catalogued(path)) is not None:
        return c.get("icon")
    try:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ICON" for t in node.targets):
                value = ast.literal_eval(node.value)
                return str(value).lower() if isinstance(value, str) else None
    except (SyntaxError, ValueError, OSError):
        pass
    return None


def read_options_file(folder):
    try:
        return json.loads((folder / ".options.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def script_options(path):
    """The script's options with the player's saved choices (shown as checkboxes on its card)."""
    saved = read_options_file(path.parent).get(path.name, {})
    out = []
    for o in declared_options(path):
        value = saved.get(o["key"], o["default"])
        try:
            value = bool(value) if o["type"] == "bool" else int(value)
        except (TypeError, ValueError):
            value = o["default"]
        out.append(dict(o, value=value))
    return out


def set_script_option(body):
    path = script_path(body.get("script", ""))
    if path is None or (not path.exists() and catalogued(path) is None):
        return "That script wasn't found."
    key = str(body.get("key", ""))
    option = next((o for o in declared_options(path) if o["key"] == key), None)
    if option is None:
        return f"{path.stem} has no option '{key}'."
    if option["type"] == "bool":
        value = bool(body.get("value"))
    else:
        try:
            value = max(0, min(1_000_000, int(body.get("value"))))
        except (TypeError, ValueError):
            return "Enter a whole number."
    data = read_options_file(path.parent)
    data.setdefault(path.name, {})[key] = value
    (path.parent / ".options.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return None


def set_script_options(body):
    """The options window's Start: every option of the script at once."""
    for key, value in (body.get("values") or {}).items():
        error = set_script_option({"script": body.get("script", ""), "key": key, "value": value})
        if error:
            return error
    return None


# User-requested: your scripts are kept with your character on the server, so signing in on
# another PC shows the same ones. Both ways every 30 s: a file changed on one side goes to the
# other (changed on both: the newer wins), one deleted since the last sync is deleted on the other
# side too. Only scripts and their data (.py .json .txt .md .csv, lib/ too), never bot.env, the
# scripts' own dot-files (logs, caches, options) or __pycache__. .script-sync.json remembers what
# was in sync last time.
SYNC_EXTENSIONS = {".py", ".json", ".txt", ".md", ".csv"}
SYNC = {"status": None, "at": 0}


def _sha1(data):
    import hashlib
    return hashlib.sha1(data).hexdigest()


def local_script_files(folder):
    files = {}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder).as_posix()
        if (not path.is_file() or path.suffix.lower() not in SYNC_EXTENSIONS or path.name == "bot.env"
                or any(part.startswith(".") or part == "__pycache__" for part in rel.split("/"))):
            continue
        data = path.read_bytes()
        if len(data) <= 1_000_000:
            files[rel] = {"sha": _sha1(data), "mtime": int(path.stat().st_mtime * 1000)}
    return files


def sync_scripts():
    name = SETTINGS.get("main")
    folder = bot_dir(name) if name else None
    if not folder or not folder.exists():
        return
    base = f"/players/{urllib.parse.quote(name)}/scripts"
    remote_list = gw("GET", base, timeout=15)
    if not isinstance(remote_list, list):
        return  # offline or not signed in: try again later
    remote = {f["path"]: f for f in remote_list}
    local = local_script_files(folder)
    state_file = folder / ".script-sync.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}

    def q(rel):
        return "?path=" + urllib.parse.quote(rel)

    def upload(rel):
        path = folder / rel
        result = gw("PUT", base + q(rel), {"content": base64.b64encode(path.read_bytes()).decode(),
                                           "mtime": local[rel]["mtime"]}, timeout=30)
        if result and result.get("ok"):
            state[rel] = local[rel]["sha"]

    def download(rel):
        result = gw("GET", base + q(rel), timeout=30)
        if not result or "content" not in result:
            return
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(result["content"]))
        mtime = result.get("mtime", 0) / 1000
        if mtime:
            os.utime(path, (mtime, mtime))
        state[rel] = result["sha"]

    for rel in sorted(set(local) | set(remote)):
        mine, theirs, last = local.get(rel), remote.get(rel), state.get(rel)
        try:
            if mine and theirs:
                if mine["sha"] == theirs["sha"]:
                    state[rel] = mine["sha"]
                elif mine["sha"] == last:
                    download(rel)
                elif theirs["sha"] == last or mine["mtime"] >= theirs["mtime"]:
                    upload(rel)
                else:
                    download(rel)
            elif mine:
                if last is not None and last == mine["sha"]:
                    (folder / rel).unlink()  # deleted on another PC
                    state.pop(rel, None)
                else:
                    upload(rel)
            else:
                if last is not None and last == theirs["sha"]:
                    gw("DELETE", base + q(rel), timeout=15)  # deleted here
                    state.pop(rel, None)
                else:
                    download(rel)
        except OSError:
            continue  # a file in use: next time
    state_file.write_text(json.dumps(state, indent=1), encoding="utf-8")
    SYNC.update(status="synced", at=time.time())


LOG_FOLDERS = (".aio-logs", ".quest-logs", ".hub-logs")
LOG_CHUNK = 2_000_000
HUB_LOG_TAIL = 6


def hub_log(who, kind, text, tail=()):
    """User-requested 2026-12-09: what this hub decides about its scripts (started, stopped and the script's last
    words, the server gone and back, a resume not started and why) goes to .hub-logs/<date>.log, which sync_logs
    sends to the server. pigeonscapey's Lumby Thiever stayed off after a server restart and nothing on the server
    could tell why: no login was even tried."""
    try:
        folder = bot_dir() / ".hub-logs"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H:%M:%S")
        lines = [f"{stamp} {who} {kind}: {text}"] + [f"{stamp} {who}   | {t}" for t in tail]
        with open(folder / (time.strftime("%Y-%m-%d") + ".log"), "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001 - the log never stops a script
        pass


def sync_logs():
    """User-requested: the group's AIO and quest logs reach the server from whichever PC runs it (the script sync
    leaves them out), so the scripts can be fixed from them there. Only what was added since last time goes up."""
    name = SETTINGS.get("main")
    folder = bot_dir(name) if name else None
    if not folder or not folder.exists():
        return
    base = f"/players/{urllib.parse.quote(name)}/logs"
    have = gw("GET", base, timeout=15)
    if not isinstance(have, dict) or "error" in have:
        return   # offline, not signed in, or an older server
    recent = time.time() - 3 * 86400
    for sub in LOG_FOLDERS:
        for path in sorted((folder / sub).glob("*.log")) if (folder / sub).exists() else []:
            try:
                size, changed = path.stat().st_size, path.stat().st_mtime
                if changed < recent:
                    continue
                rel = f"{sub}/{path.name}"
                sent = int(have.get(rel, 0))
                if size == sent:
                    continue
                if size < sent:
                    sent = 0   # cut short or started over here: send it again
                with open(path, "rb") as f:
                    f.seek(sent)
                    data = f.read(LOG_CHUNK)
                gw("POST", base + "?path=" + urllib.parse.quote(rel),
                   {"offset": sent, "content": base64.b64encode(data).decode()}, timeout=60)
            except OSError:
                continue


# User-requested (2026-11-11): one copy of Bot Scape's scripts, on the server. The hub keeps its scripts/botscape folder
# in step with what this account gets (the free Lumby series for everyone; all of them for the host's accounts and
# admins) and learns which ones are locked ("coming later", not for sale). The download's Lumby files stay as the
# fallback while the server can't be reached.
BOTSCAPE_SYNC = {"locked": [], "at": 0.0}
BOTSCAPE_STATE = PACKAGED_SCRIPTS / ".botscape-sync.json"


def sync_botscape_scripts():
    name = SETTINGS.get("main")
    if not name:
        return
    base = f"/players/{urllib.parse.quote(name)}/botscape"
    listing = gw("GET", base, timeout=15)
    if not isinstance(listing, dict) or "files" not in listing:
        return   # offline, not signed in, or an older server
    try:
        state = json.loads(BOTSCAPE_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    listed = set()
    for f in listing["files"]:
        rel = f["path"]
        listed.add(rel)
        path = PACKAGED_SCRIPTS / rel
        try:
            if path.is_file() and _sha1(path.read_bytes()) == f["sha"]:
                state[rel] = f["sha"]
                continue
            got = gw("GET", base + "?path=" + urllib.parse.quote(rel), timeout=30)
            if not isinstance(got, dict) or "content" not in got:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(got["content"]))
            state[rel] = got.get("sha", f["sha"])
        except OSError:
            continue   # in use: next time
    # Files it synced before that this account no longer gets (and nobody changed here) go.
    for rel in [r for r in state if r not in listed]:
        path = PACKAGED_SCRIPTS / rel
        try:
            if path.is_file() and _sha1(path.read_bytes()) == state[rel]:
                path.unlink()
            state.pop(rel, None)
        except OSError:
            continue
    try:
        BOTSCAPE_STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    except OSError:
        pass
    BOTSCAPE_SYNC.update(locked=listing.get("locked") or [], at=time.time())


# The project's own folder (it has SERVER.bat) is where the scripts are written: never sync the server's copies over
# them, even when its hub plays on the live server (2026-11-12: that overwrote an edit not yet committed).
SOURCE_CHECKOUT = (ROOT / "SERVER.bat").exists()


def script_sync_loop():
    while True:
        try:
            if not is_host() and not SOURCE_CHECKOUT:
                sync_scripts()
        except Exception as e:  # never let the sync take the hub down
            SYNC.update(status=f"error: {e}")
        try:
            if not is_host() and not SOURCE_CHECKOUT:
                sync_botscape_scripts()
        except Exception:  # noqa: BLE001 - never let the sync take the hub down
            pass
        try:
            if not is_host():
                sync_logs()
        except Exception:  # noqa: BLE001 - logs are a nice-to-have
            pass
        time.sleep(30)


# Bot Scape scripts renamed or retired: the hub's updater adds files but never deletes them, so they're removed here
# (an old "Cowhide Crafter.py" would show as a second, unlocked copy of the vote shop's Lumby Cowhide Crafter).
RETIRED_SCRIPTS = ("Cowhide Crafter.py",)


def remove_retired_scripts():
    for name in RETIRED_SCRIPTS:
        try:
            (PACKAGED_SCRIPTS / name).unlink(missing_ok=True)
        except OSError:
            pass


METHODS_ASKED = [0.0]   # when the skill scripts' methods were last asked for (list_scripts)


def list_scripts():
    """Bot Scape's own scripts first, then the player's (bots/<main>/*.py). Vote-shop scripts carry whether
    this account has unlocked them (locked, cost, shopId), as on the website."""
    remove_retired_scripts()
    packaged = [e for e in script_entries(PACKAGED_SCRIPTS, "botscape") if e["file"] not in RETIRED_SCRIPTS]
    shop = vote_state()["shop"]
    # Each skill script's methods for its Auto / Choose method (user-requested 2026-12-01, as on the website): the
    # server's list, asked in the background (refresh_votes).
    sb = _server_bots()
    known = sb.METHODS if sb else {}
    if sb and not known and time.time() - METHODS_ASKED[0] > 60:
        METHODS_ASKED[0] = time.time()
        threading.Thread(target=lambda: sb.methods(gateway_url(), AUTH["token"]), daemon=True).start()
    for entry in packaged:
        stem = Path(entry["file"]).stem
        if known.get(stem):
            entry["methods"] = [{"name": m["name"], "level": m["level"], **({"group": m["group"]} if m.get("group") else {})} for m in known[stem]]
    # User-reported 2026-12-09 ("the unlocked scripts from voting show up only in the browser not the HUB"): the hub
    # only listed scripts with a file here, and the server scripts (.kt, every one since 2026-12-03) have none on a
    # player's PC: the server syncs only .py files. Every script the website lists for this account is listed too,
    # as on the website (run on the game server, RUNNER.run).
    have = {Path(e["file"]).stem for e in packaged}
    for stem, item in VOTES.get("listed", {}).items():
        if stem in have or item.get("quester") or "/" in stem or "\\" in stem or stem.startswith("."):
            continue
        packaged.append({"id": f"botscape/{stem}.py", "file": f"{stem}.py", "name": item.get("name") or stem,
                         "source": "botscape", "description": item.get("description") or "",
                         "skill": script_skill(stem), "options": list(item.get("options") or []), "icon": "botscape",
                         "serverOnly": True, "locked": bool(item.get("locked")),
                         **{k: item[k] for k in ("cost", "shopId", "trialUntil", "trialName", "methods") if k in item}})
        have.add(stem)
    for entry in packaged:
        item = shop.get(Path(entry["file"]).stem) or shop.get(entry["name"])
        if item:
            # The shop's name ("Agility (P2P)"), as on the website (user-reported 2026-12-15: the hub showed "P2P Agility",
            # the file's name, so its tier cards never grouped or got the F2P/P2P glow).
            entry.update(shop=True, locked=bool(item.get("locked")), cost=item.get("cost"), shopId=item.get("shopId"),
                         name=item.get("name") or entry["name"])
    # User-requested 2026-11-26: the AIO Quester (Auto / Choose quests, as on the website). It runs on the game server,
    # which decides the quests (players: the released free ones), so a player's hub lists it without the .py file.
    quester = VOTES.get("quester")
    if quester:
        entry = next((e for e in packaged if e["file"] == "AIOQuester.py"), None)
        if entry is None:
            entry = {"id": "botscape/AIOQuester.py", "file": "AIOQuester.py", "source": "botscape", "skill": None,
                     "options": [], "icon": "botscape", "serverOnly": True}
            packaged.insert(0, entry)
        entry.update(name="AIO Quester", description=quester.get("description") or "", quester=True, locked=False)
    # Bot Scape scripts this account doesn't get yet aren't listed (user-requested 2026-11-11: hide the "Coming later"
    # cards); locked_reason still refuses them by name.
    return packaged + script_entries(bot_dir(), "mine")


# User-requested (2026-11-09): the hub has the website's vote shop. Some Bot Scape scripts are unlocked with vote
# points; the website says which (its /api/scripts, which also knows the host's exempt accounts) and keeps the
# points. Asked in the background at most every 30 s. Not signed in to zazuosu or the website down: none locked.
VOTES = {"at": 0.0, "busy": False, "shop": {}, "listed": {}, "votes": None, "quester": None}


def web_listed(stem):
    """A Bot Scape script the website lists for this account (its /api/scripts): free, bought with votes, on trial or
    locked in the shop. They run on the game server, so a player's PC has no file for them."""
    return VOTES.get("listed", {}).get(stem)


def refresh_votes():
    try:
        scripts = website("GET", "api/scripts", timeout=8)
        if isinstance(scripts.get("scripts"), list):
            VOTES["shop"] = {s["id"]: s for s in scripts["scripts"] if s.get("shopId")}
            VOTES["listed"] = {s["id"]: s for s in scripts["scripts"] if s.get("id")}
            # User-requested 2026-11-26: the AIO Quester card, when the game server opens quests to this account.
            VOTES["quester"] = next((s for s in scripts["scripts"] if s.get("quester")), None)
        sb = _server_bots()
        if sb and not sb.METHODS:
            sb.methods(gateway_url(), AUTH["token"])
        votes = website("GET", "api/votes", timeout=8)
        if "points" in votes:
            VOTES["votes"] = {k: votes.get(k) for k in ("points", "nextVoteInMs", "unlocks")}
    except Exception:  # noqa: BLE001 - offline: keep what we knew
        pass
    finally:
        VOTES["at"], VOTES["busy"] = time.time(), False


def vote_state(now=False):
    if not zazuosu_token():
        return VOTES
    if now:
        refresh_votes()
    elif time.time() - VOTES["at"] > 30 and not VOTES["busy"]:
        VOTES["busy"] = True
        threading.Thread(target=refresh_votes, daemon=True).start()
    return VOTES


def locked_reason(script):
    """Why `script` ('botscape/Lumby Cow Killer.py') can't run here: a vote-shop script not unlocked yet, or a Bot
    Scape script that isn't available to this account yet."""
    source, _, name = script.rpartition("/")
    if source == "botscape" and Path(name).stem == "AIOQuester" and VOTES.get("quester"):
        return None   # the game server decides its quests
    if source == "botscape" and Path(name).stem in {i.get("name") for i in BOTSCAPE_SYNC["locked"]}:
        return f"{Path(name).stem} is coming later: it isn't available yet."
    item = VOTES["shop"].get(Path(name).stem) if source == "botscape" else None
    if item and item.get("locked"):
        return f"{item.get('name') or Path(name).stem} is locked: unlock it for {item.get('cost')} vote points first."
    return None


def buy_vote(body):
    """Unlock a vote-shop script with vote points (the website does it and keeps the points)."""
    answer = website("POST", "api/votes/buy", {"id": body.get("id")})
    if answer.get("error"):
        return answer["error"]
    vote_state(now=True)
    return None


def _server_bots():
    """launcher/server_bots.py (ServerProc), or None on an install without it."""
    try:
        if str(ROOT / "launcher") not in sys.path:
            sys.path.insert(0, str(ROOT / "launcher"))
        import server_bots
        return server_bots
    except ImportError:
        return None


def script_path(script):
    """'botscape/Mining.py' or 'mine/MyScript.py' (a bare file name means the player's own)."""
    source, _, name = script.rpartition("/")
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    folder = PACKAGED_SCRIPTS if source == "botscape" else bot_dir()
    return folder / name


# User-requested: a script's right-click menu opens it in your code editor, or a terminal (plain or
# with an AI coding tool) in your scripts folder. Only programs found on this PC are offered.
def _first_existing(*paths):
    for path in paths:
        if path and Path(path).exists():
            return str(path)
    return None


def _env_path(var, *parts):
    base = os.environ.get(var)
    return str(Path(base, *parts)) if base else None


def find_editors():
    found = []
    candidates = [
        ("vscode", "VS Code", shutil.which("code") or _first_existing(
            _env_path("LOCALAPPDATA", "Programs", "Microsoft VS Code", "Code.exe"),
            _env_path("ProgramFiles", "Microsoft VS Code", "Code.exe"))),
        ("cursor", "Cursor", shutil.which("cursor") or _first_existing(
            _env_path("LOCALAPPDATA", "Programs", "cursor", "Cursor.exe"))),
        ("windsurf", "Windsurf", shutil.which("windsurf") or _first_existing(
            _env_path("LOCALAPPDATA", "Programs", "Windsurf", "Windsurf.exe"))),
        ("pycharm", "PyCharm", shutil.which("pycharm64") or shutil.which("pycharm")),
        ("sublime", "Sublime Text", shutil.which("subl") or _first_existing(
            _env_path("ProgramFiles", "Sublime Text", "sublime_text.exe"),
            _env_path("ProgramFiles", "Sublime Text 3", "sublime_text.exe"))),
        ("notepadpp", "Notepad++", _first_existing(
            _env_path("ProgramFiles", "Notepad++", "notepad++.exe"),
            _env_path("ProgramFiles(x86)", "Notepad++", "notepad++.exe"))),
    ]
    for key, name, exe in candidates:
        # A command-line launcher (bin\code.cmd) → the editor's own .exe next to its bin folder:
        # cmd mangles quoted paths with spaces ("Lumby Chicken Killer.py").
        if exe and exe.lower().endswith((".cmd", ".bat")):
            folder = Path(exe).resolve().parent.parent
            real = next((str(f) for f in folder.glob("*.exe") if f.stem.lower() in (key, name.lower().replace(" ", ""),
                                                                                    "code", "cursor", "windsurf")), None)
            exe = real or exe
        if exe:
            found.append({"id": key, "name": name, "exe": exe, "folder": key in ("vscode", "cursor", "windsurf", "sublime")})
    found.append({"id": "notepad", "name": "Notepad", "exe": "notepad.exe", "folder": False})
    return found


def find_ai_tools():
    tools = [("claude", "Claude Code"), ("codex", "Codex"), ("gemini", "Gemini CLI"), ("aider", "Aider")]
    return [{"id": cmd, "name": name} for cmd, name in tools if shutil.which(cmd)]


EDITORS = find_editors()
AI_TOOLS = find_ai_tools()


def open_in_editor(body):
    return open_path_in_editor(script_path(body.get("script", "")), body.get("editor"))


def open_path_in_editor(path, editor_id):
    editor = next((e for e in EDITORS if e["id"] == editor_id), None)
    if path is None or not path.exists() or editor is None:
        return "That script or editor wasn't found."
    SETTINGS["editor"] = editor["id"]   # "Open in ..." uses the last editor you picked
    save_settings(SETTINGS)
    # Folder-aware editors get the whole scripts folder (and the file), so an AI in them sees it all.
    args = [editor["exe"], str(path.parent), str(path)] if editor["folder"] else [editor["exe"], str(path)]
    if editor["exe"].lower().endswith((".cmd", ".bat")):
        args = ["cmd", "/c"] + args
    subprocess.Popen(args, cwd=path.parent, creationflags=NO_WINDOW)
    return None


def open_terminal(body):
    folder = bot_dir()
    tool = body.get("tool") or ""
    if tool and tool not in {t["id"] for t in AI_TOOLS}:
        return "That AI tool wasn't found."
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.which("wt"):
        args = ["wt", "-d", str(folder)] + (["cmd", "/k", tool] if tool else [])
    else:
        args = ["cmd", "/c", "start", "", "cmd", "/k", f'cd /d "{folder}"' + (f" && {tool}" if tool else "")]
    subprocess.Popen(args, cwd=folder)
    return None


class Runner:
    """Script processes (one per character) and their combined output."""

    def __init__(self):
        self.procs = {}       # character -> (script, process, started)
        self.scripts = {}     # character -> the script id it last ran ("botscape/X.py")
        self.quests = {}      # character -> the AIO Quester's chosen quests ([]: Auto)
        self.method_args = {}  # character -> a skill script's chosen method's args ([]: Auto), SkillMethods.kt
        self.resume = {}      # character -> script id to restart once the server is back
        self.client_wait = {}  # character -> since when its resume waits for its game client
        self.back_at = {}      # character -> when its script was started again after a server restart
        self.retries = {}      # character -> tries in a row after an error stop (the wait grows with it)
        self.retry_at = {}     # character -> when its queued retry may start
        self.held = set()     # characters stopped by hand: Auto doesn't restart them
        self.lines = deque(maxlen=3000)
        self.next_id = 1
        self.lock = threading.Lock()
        self.tails = {}   # character -> its script's last output lines (why it stopped, for the hub log)

    def add(self, who, text, kind="out"):
        with self.lock:
            self.lines.append({"id": self.next_id, "who": who, "text": text, "kind": kind,
                               "time": time.strftime("%H:%M:%S")})
            self.next_id += 1
            if kind == "out":
                self.tails.setdefault(who, deque(maxlen=HUB_LOG_TAIL)).append(text)
                return
            tail = list(self.tails.pop(who, ())) if kind == "stop" else []
        hub_log(who, kind, text, tail)

    def since(self, after):
        with self.lock:
            return [line for line in self.lines if line["id"] > after]

    def running(self):
        with self.lock:
            return {who: {"script": s, "started": started} for who, (s, p, started) in self.procs.items()
                    if p.poll() is None}

    def run(self, who, script, quests=None, method=None, brain=None):
        """quests: the AIO Quester's chosen quests ([] for Auto); None keeps the last ones (a resumed run).
        method: a skill script's chosen method by name ("" for Auto); None keeps the last one (a resumed run).
        brain: the Inferno card's "Use the Inferno brain" (ServerInferno --brain); None keeps the last choice."""
        if who not in getattr(self, "resuming", set()):
            # Started by hand: its errors aren't retried (only a run a server restart brought back is).
            self.back_at.pop(who, None)
            self.retries.pop(who, None)
            self.retry_at.pop(who, None)
        if quests is None:
            quests = self.quests.get(who, [])
        self.quests[who] = list(quests)
        if method is not None:
            # User-requested 2026-12-01: every skill script's Auto / Choose method, as on the website.
            sb = _server_bots()
            chosen = sb.method_args(Path(script).stem, method, gateway_url(), AUTH["token"]) if (sb and method) else None
            if method and chosen is None:
                msg = f"{Path(script).stem} has no method called {method}."
                self.add(who, f"Not started: {msg}", "error")
                return msg
            self.method_args[who] = chosen or []
        if brain is not None and Path(script).stem == "Inferno":
            # One of your own brains (Scripts > AI scripts, user-asked 2026-12-18): uploaded to the server under your
            # account first, then played with --brain-of (the server plays only the run's own account's brain).
            if isinstance(brain, str) and brain.startswith("mine:"):
                failed = ADMIN_HOOKS["upload_mine"](brain[5:]) if "upload_mine" in ADMIN_HOOKS else "That brain isn't on this PC."
                if failed:
                    self.add(who, f"Not started: {failed}", "error")
                    return failed
                self.method_args[who] = ["--brain-of", SETTINGS["main"].lower()]
            else:
                self.method_args[who] = ["--brain"] if brain else []
        locked = locked_reason(script)
        if locked:
            self.add(who, f"Not started: {locked}", "error")
            return locked
        # Not when another PC already runs a script on this character, whichever way this start came (resumed
        # after a restart or an update too). Two PCs drove simba's group at once: each walk cut the other's trips
        # short and closed its bank ("Stopped", "couldn't open Draynor bank"), user-reported via the logs.
        if who not in self.procs:
            try:
                running = http("GET", map_url() + "/api/running", timeout=3) or {}
            except Exception:
                running = {}
            other = running.get(who.lower()) if isinstance(running, dict) else None
            # Another computer: this one's own entries (a hub before an update had another process id) don't count.
            if isinstance(other, dict) and str(other.get("pc") or "").split(":")[0] not in ("", socket.gethostname()):
                with self.lock:
                    self.resume.pop(who, None)
                msg = f"Not started: {other.get('script') or 'a script'} already runs on {shown_name(who)} on {other.get('pc')}"
                self.add(who, msg, "error")
                return msg
        self.stop(who, quiet=True)
        path = script_path(script)
        quester = path is not None and path.stem == "AIOQuester" and bool(VOTES.get("quester"))
        if path is None or (not path.exists() and not quester and catalogued(path) is None
                            and not (path.parent.resolve() == PACKAGED_SCRIPTS.resolve() and web_listed(path.stem))):
            return f"No script {script}"
        python = sys.executable.replace("pythonw.exe", "python.exe")
        env = dict(os.environ, BOT_GATEWAY=gateway_url(), BOT_ACTIVITY=map_url() + "/api/activity",
                   PYTHONIOENCODING="utf-8", BOT_MAIN=SETTINGS["main"].lower(), RS_BOT=who.lower(),
                   BOT_DISPLAY=shown_name(who))   # a member's login is hidden (g_...): the SDK's messages use this
        auth_headers()
        if AUTH["token"]:
            env["BOT_TOKEN"] = AUTH["token"]
        server_bots = _server_bots()
        python_only = getattr(self, "python_only", {}).get(who, 0) > time.time()
        proc = None
        # Only admins and simba's group get the server-side scripts for now (the server says: server_bots.allowed).
        if (script.startswith("botscape/") and server_bots and not python_only
                and server_bots.enabled(path.stem, gateway=gateway_url(), token=AUTH["token"])):
            # User-requested (2026-11-17), like the website: a Bot Scape script with a server-side version runs inside
            # the game server, no Python process here (the player's own scripts always run here).
            try:
                # The AIO brain on the server can't read this PC: the Run window's choices go along (server_bots.aio_settings).
                proc = server_bots.ServerProc(gateway_url(), who, path.stem, SETTINGS["main"],
                                              read_env().get("PASSWORD") or "", AUTH["token"],
                                              args=server_bots.aio_settings(path) if path.stem == "AIO"
                                              else self.quests.get(who, []) if path.stem == "AIOQuester"
                                              else self.method_args.get(who, []),
                                              # Back after an update: the server started the run again itself (RunResume),
                                              # so it's followed, not started over.
                                              attach=who in getattr(self, "resuming", set()))
            except RuntimeError as e:
                # The server said no (not for this group yet, or it couldn't start it): the Python script runs instead.
                self.add(who, f"{path.stem}: not server-side ({e}); running the Python script", "start")
                proc = None
        # Not released yet for this player (user-asked 2026-12-03, like the website): no Python copy instead.
        if (proc is None and script.startswith("botscape/") and server_bots
                and server_bots.unreleased(gateway_url(), AUTH["token"], path.stem)):
            msg = f"The {path.stem} isn't released yet."
            self.add(who, f"Not started: {msg}", "error")
            return msg
        if proc is None and not path.exists():
            # The server scripts have no Python copy here (the AIO Quester, and since 2026-12-03 every .kt one).
            msg = f"The {'AIO Quester' if path.stem == 'AIOQuester' else path.stem} runs on the game server, which can't start it right now. Try again in a minute."
            self.add(who, f"Not started: {msg}", "error")
            return msg
        if proc is None:
            proc = subprocess.Popen([python, "-u", str(path), who, "--main", SETTINGS["main"]]
                                    + (self.quests.get(who) or [] if path.stem == "AIOQuester" else []), cwd=bot_dir(),
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", env=env, creationflags=NO_WINDOW)
        with self.lock:
            self.held.discard(who)
            self.procs[who] = (path.stem, proc, time.time())
            self.scripts[who] = script
            self.resume.pop(who, None)
        self.add(who, f"{path.stem} kept running" if getattr(proc, "attached", False) else f"{path.stem} started", "start")
        threading.Thread(target=self.read, args=(who, proc, path.stem), daemon=True).start()
        return None

    def read(self, who, proc, script):
        lost = False
        refused = False
        started = time.time()
        for line in proc.stdout:
            line = line.rstrip("\n")
            kind = "error" if ("Traceback" in line or "Error" in line or line.startswith("Stopped")) else "out"
            lost = lost or bool(SERVER_GONE.search(line))
            refused = refused or bool(LOGIN_REFUSED.search(line))
            self.add(who, line, kind)
        code = proc.wait()
        if getattr(proc, "server", False) and code == 9:
            # The server-side script reached something it can't do yet: the Python script carries on, as the website
            # does (Python for this character for the next hour).
            if not hasattr(self, "python_only"):
                self.python_only = {}
            self.python_only[who] = time.time() + 3600
            again = self.scripts.get(who)
            with self.lock:
                current = self.procs.get(who)
                if current is not None and current[1] is proc:
                    del self.procs[who]
            if again:
                self.add(who, f"{script}: the server-side script handed over; running the Python script", "start")
                threading.Thread(target=self.run, args=(who, again), daemon=True).start()
                return
        self.add(who, f"{script} stopped" + (f" (exit {code})" if code else ""), "stop")
        with self.lock:
            current = self.procs.get(who)
            ours = current is not None and current[1] is proc   # not stopped by hand (Stop removes it first)
            if ours:
                del self.procs[who]
        # User-requested: a script the server dropped (a restart, an update) carries on by itself
        # once the server is back.
        # Whatever its exit code: a user's own script may end "cleanly" when the connection drops. pigeonscape's three
        # Air Runecrafters stayed off after the 2026-12-09 00:12 server update while its Ardougne Baker came back.
        if ours and (lost or not server_reachable()):
            with self.lock:
                self.resume[who] = self.scripts.get(who)
            self.add(who, f"The server went away: {script} continues when it's back", "start")
            return
        # Stopped with an error after a server restart brought it back: tried again, and again, for as long as it takes
        # (user-asked 2026-12-12: "tries it infinitely"). pigeonscapex's own prayer script was back at 17:21:50 after an
        # update, stopped itself at 17:29 on "I can't reach that!" (the restart left it elsewhere) and stayed off all
        # night. The wait grows (30 s, 1, 2, 5, then every 10 min) and starts over after a run of 30+ minutes. Never when
        # the server refused the login (a wrong password, a ban, a lockout: no guessing), after a clean finish, or once
        # the player pressed Stop. Only the script the player was running, on their own character, with its own login.
        if ours and code and who in self.back_at and not refused:
            n = 1 if time.time() - started >= 1800 else self.retries.get(who, 0) + 1
            self.retries[who] = n
            wait = (30, 60, 120, 300)[n - 1] if n <= 4 else 600
            with self.lock:
                self.retry_at[who] = time.time() + wait
                self.resume[who] = self.scripts.get(who)
            self.add(who, f"{script} stopped (exit {code}) after the server restart: trying again in "
                          + (f"{wait} s" if wait < 60 else f"{wait // 60} min") + f" (try {n})", "start")

    def resume_loop(self):
        """Restarts the scripts the server dropped, once it answers again (and logins work)."""
        back_since = None
        while True:
            time.sleep(5)
            if not self.resume:
                back_since = None
                continue
            if not server_reachable():
                back_since = None
                continue
            back_since = back_since or time.time()
            if time.time() - back_since < 20:      # give the restarted server a moment
                continue
            # A character with a game client open waits until that client has logged back in: a
            # script that logs in first plays an unseen session the client then takes over, and
            # looks running while doing nothing (user-reported). The rest start right away.
            online = None
            with self.lock:
                todo = dict(self.resume)
            for who, script in todo.items():
                if time.time() < self.retry_at.get(who, 0):
                    continue
                if not script or who in self.running():
                    with self.lock:
                        self.resume.pop(who, None)
                    continue
                if client_open_for(who):
                    if online is None:
                        try:
                            online = {str(n).lower() for n in (gw("GET", "/players", timeout=3) or [])}
                        except Exception:
                            online = set()
                    if who.lower() not in online:
                        waited = self.client_wait.setdefault(who, time.time())
                        # Up to 2 minutes for the client (10 before): a client that came back on its login screen kept
                        # the player's scripts waiting the whole 10 (pigeonscape, 2026-12-09 00:12-00:22).
                        if time.time() - waited < 120:
                            continue
                with self.lock:
                    self.resume.pop(who, None)
                self.client_wait.pop(who, None)
                self.add(who, "The server is back: continuing", "start")
                if not hasattr(self, "resuming"):
                    self.resuming = set()
                self.resuming.add(who)
                if who not in self.retry_at:
                    self.back_at[who] = time.time()
                    self.retries.pop(who, None)
                self.retry_at.pop(who, None)
                try:
                    error = self.run(who, script)
                finally:
                    self.resuming.discard(who)
                if error:
                    self.add(who, error, "error")

    def stop(self, who, quiet=False):
        with self.lock:
            self.resume.pop(who, None)
            # Stopped by hand: no more tries after errors until a restart brings it back again.
            self.back_at.pop(who, None)
            self.retry_at.pop(who, None)
            self.retries.pop(who, None)
            entry = self.procs.pop(who, None)
        if entry and entry[1].poll() is None:
            if getattr(entry[1], "server", False):
                entry[1].terminate()   # a server-side bot: the game server stops it (its pid is 0)
            else:
                subprocess.run(["taskkill", "/PID", str(entry[1].pid), "/T", "/F"], capture_output=True,
                               creationflags=NO_WINDOW)
            # Hand the character back: a server-side bot logs out, an attached one lets go.
            threading.Thread(target=gw, args=("POST", f"/bots/{urllib.parse.quote(who)}/logout"),
                             daemon=True).start()
            if not quiet:
                self.add(who, f"{entry[0]} stopped", "stop")

    def stop_local(self):
        """The scripts running on this PC only: closing the hub leaves the server-side ones running on the game server
        (user-reported 2026-12-10: "when they close hub their account LOGS OFF AND SCRIPT STOP"), as closing the
        website does. Reopened, the hub lists them as the group's server runs (serverRuns) and can stop them."""
        with self.lock:
            local = [who for who, entry in self.procs.items() if not getattr(entry[1], "server", False)]
        threads = [threading.Thread(target=self.stop, args=(who,), daemon=True) for who in local]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

    def stop_all(self):
        # All at once (user-reported: STOP ALL felt chunky: each taskkill waited for the one before).
        threads = [threading.Thread(target=self.stop, args=(who,), daemon=True) for who in list(self.procs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)


# Script output that means the server went away (not a bug in the script).
# "is offline" / "No such bot": a restart saves and logs everyone out and the server answers that for a minute or two
# before it stops; a player's own script that stopped there wasn't started again (pigeonscape, 2026-12-08).
# The server turned the login down for good (the SDK's RELOGIN_FATAL and its stop line): never tried again.
LOGIN_REFUSED = re.compile(r"won't let us back in|wrong (character name or )?password|too many wrong passwords|banned"
                           r"|account is locked", re.I)

# "lost the game server" is server_bots.ServerProc's own line: without it a server-side script (the AIO Quester) was shown
# as "stopped (exit 1)" after every update and never followed again, while the server had it running (pigeonscape, 2026-12-27).
SERVER_GONE = re.compile(r"not reachable|lost the game server|WinError 1006[01]|ConnectionReset|RemoteDisconnected|Connection aborted"
                         r"|Connection refused|timed out|server is offline|Server offline"
                         r"|\bis offline\b|Bot is offline|No such bot|is not online", re.I)


CLIENTS_OPEN = {"names": set(), "fast": set(), "at": 0.0}   # fast: those of them in the Rust client


def clients_open():
    """Lower-case names with a game client of this install open, refreshed at most every 5 s in the background
    (the process query takes about a second; the character list asks every refresh)."""
    # A scan no longer uses WMI (see client_windows), so it can be every 5 s again.
    if time.time() - CLIENTS_OPEN["at"] > 5:
        CLIENTS_OPEN["at"] = time.time()

        def scan():
            CLIENTS_OPEN["names"] = client_logins()
        threading.Thread(target=scan, daemon=True).start()
    return CLIENTS_OPEN["names"]


JAVA_CMDLINES = {}   # (pid, start time) -> command line: a process's command line never changes


def client_windows():
    """This install's game clients that have a window: (command line, process id, window). No WMI: the process list is a
    Toolhelp snapshot, each new java's command line is read once from the process itself, and windows come
    from EnumWindows. User-reported: WMI Provider Host at 68 % on the server PC from the hubs' and the
    monitor's PowerShell process queries."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    f = fast_client()
    fast = [f.PLAY, f.WATCH] if f else []
    k32, user32, ntdll = ctypes.windll.kernel32, ctypes.windll.user32, ctypes.windll.ntdll
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    pids = []
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() in ("java.exe", "javaw.exe", *fast):
                pids.append(entry.th32ProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    if not pids:
        JAVA_CMDLINES.clear()
        return []

    # Only a client with a window counts (Get-Process' MainWindowHandle: a visible, unowned top-level window).
    windowed = {}
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def on_window(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):   # GW_OWNER
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            windowed.setdefault(pid.value, hwnd)
        return True
    user32.EnumWindows(proc(on_window), 0)

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    seen, out = set(), []
    for pid in pids:
        handle = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                continue
            key = (pid, times[0].dwHighDateTime, times[0].dwLowDateTime)
            if key not in JAVA_CMDLINES:
                size = wintypes.ULONG(0)
                ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(size))  # ProcessCommandLineInformation
                buf = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(UNICODE_STRING)) + 2)
                if ntdll.NtQueryInformationProcess(handle, 60, buf, len(buf), ctypes.byref(size)) != 0:
                    continue
                us = UNICODE_STRING.from_buffer(buf)
                JAVA_CMDLINES[key] = ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
            seen.add(key)
            if pid in windowed:
                out.append((JAVA_CMDLINES[key], pid, windowed[pid]))
        finally:
            k32.CloseHandle(handle)
    for key in set(JAVA_CMDLINES) - seen:
        del JAVA_CMDLINES[key]
    # Only this install's clients (the root, exactly: another install's path can start with this one's).
    mine = re.compile(r"botscape\.root=" + re.escape(str(ROOT)) + r"([\s\"]|$)", re.I)
    exes = [str(e).lower() for e in (f.find(ROOT, n) for n in fast) if e]
    return [w for w in out if mine.search(w[0]) or any(w[0].lower().lstrip('"').startswith(e) for e in exes)]


def fast_windows(name, who, server):
    """The Rust client's windows (fast_client.PLAY or WATCH) logged in, or logging in, as [who] on [server]; [who] None:
    every one the hub opened. (process id, window, its title)."""
    f = fast_client()
    exe = f and f.find(ROOT, name)
    if not exe:
        return []
    import ctypes
    out = []
    for line, pid, hwnd in client_windows():
        login = f.character_of(line)
        if not line.lower().lstrip('"').startswith(str(exe).lower()) or not login or f"--server {server}:" not in line:
            continue
        if who is None or login == who.lower():
            text = ctypes.create_unicode_buffer(200)
            ctypes.windll.user32.GetWindowTextW(ctypes.c_void_p(hwnd), text, 200)
            out.append((pid, hwnd, text.value))
    return out


def focus_fast(name, who, server):
    """The Rust client in the game as [who] comes to the front: True. One left at its login screen (logged out, the
    fight over) is closed, so a fresh one can log in."""
    try:
        for pid, hwnd, title in fast_windows(name, who, server):
            if fast_client().in_game(title):
                fast_client().bring_up(hwnd)
                return True
            fast_client().close(pid)
    except Exception:  # noqa: BLE001 - a failed scan: open another
        pass
    return False


def client_login_names():
    names, fast = set(), set()
    f = fast_client()
    for line, _, _ in client_windows():
        if f and "botscape.root=" not in line:
            if f.character_of(line):
                names.add(f.character_of(line))
                fast.add(f.character_of(line))
            continue
        m = re.search(r"-Dbotscape\.login=([^\s\"]*)", line)
        names.add(((m.group(1) if m else "") or SETTINGS.get("main", "")).lower())
    CLIENTS_OPEN["fast"] = fast
    return names


def client_logins():
    try:
        return client_login_names()
    except Exception:  # noqa: BLE001 - a failed scan shows no client icons rather than ending the hub
        return set()


def client_open_for(who):
    """Is a Bot Scape game client of this install running as `who`?"""
    return who.lower() in client_logins()


def server_reachable():
    try:
        gw("GET", "/players", timeout=3)
        return True
    except Exception:
        return False


RUNNER = Runner()
threading.Thread(target=RUNNER.resume_loop, daemon=True).start()


# --- xp tracking ---------------------------------------------------------------------------------

class XpTracker:
    """XP per hour for each character since the launcher started (or the player pressed Reset).

    Family members share their skills, so the shared xp goes up on everyone at once; the server
    also reports the xp each character earned itself ("earned"), which is what is tracked here.
    An older server without it falls back to the shared xp (then every member shows the same).
    """

    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()

    def update(self, name, stats):
        key = "earned" if any("earned" in s for s in stats.values()) else "xp"
        values = {skill: s.get(key, 0) for skill, s in stats.items()}
        now = time.time()
        with self.lock:
            sess = self.sessions.get(name)
            # A new session when there is none, or the server restarted (its counters went down).
            if not sess or sess["key"] != key or any(v < sess["now"].get(k, 0) for k, v in values.items()):
                sess = self.sessions[name] = {"key": key, "since": now, "start": values, "now": values,
                                              "first": {}, "lastGain": {}, "seen": now}
            for skill, value in values.items():
                if value > sess["now"].get(skill, 0):
                    # A skill's rate counts from just before its first gain, like RuneLite's xp tracker.
                    sess["first"].setdefault(skill, sess["seen"])
                    sess["lastGain"][skill] = now
            sess["now"], sess["seen"] = values, now

    def reset(self, name=None):
        with self.lock:
            for who in ([name] if name else list(self.sessions)):
                self.sessions.pop(who, None)

    def report(self, name):
        with self.lock:
            sess = self.sessions.get(name)
            if not sess:
                return None
            now = time.time()
            skills = {}
            for skill, first in sess["first"].items():
                gained = sess["now"].get(skill, 0) - sess["start"].get(skill, 0)
                if gained > 0:
                    hours = max(now - first, 60) / 3600
                    skills[skill] = {"gained": gained, "perHour": int(gained / hours),
                                     "lastGain": sess["lastGain"].get(skill)}
            total = sum(s["gained"] for s in skills.values())
            hours = max(now - min(sess["first"].values(), default=now), 60) / 3600
            return {"since": sess["since"], "ownXp": sess["key"] == "earned", "skills": skills,
                    "gained": total, "perHour": int(total / hours) if total else 0}


XP = XpTracker()


def family_xp(reports):
    """The whole family's rates: the sum of what each member earned."""
    reports = [r for r in reports if r]
    if not reports:
        return None
    if not all(r["ownXp"] for r in reports):
        return max(reports, key=lambda r: r["gained"])  # shared xp only: every member shows the same
    skills = {}
    for r in reports:
        for skill, s in r["skills"].items():
            out = skills.setdefault(skill, {"gained": 0, "perHour": 0, "lastGain": 0})
            out["gained"] += s["gained"]
            out["perHour"] += s["perHour"]
            out["lastGain"] = max(out["lastGain"] or 0, s["lastGain"] or 0)
    return {"since": min(r["since"] for r in reports), "ownXp": True, "skills": skills,
            "gained": sum(r["gained"] for r in reports), "perHour": sum(r["perHour"] for r in reports)}


# --- overview (polled by the UI) -----------------------------------------------------------------

class World:
    """Everything the interface shows, refreshed every two seconds in the background."""

    def __init__(self):
        self.data = {"online": False, "embedded": EMBEDDED, "zazuosu": {k: ZAZUOSU[k] for k in ("status", "error")}}
        self.lock = threading.Lock()
        self.auto_clone_wait = 0
        self.auto_aio_at = {}   # member -> when Auto last started AIO on it

    def loop(self):
        while True:
            try:
                self.refresh()
            except Exception as e:  # never let the poller die
                # User-reported: the hub showed "Server offline" now and then while the server was up. An
                # error further into a refresh (a slow group or activity read) isn't the server being down:
                # keep showing the last good picture.
                with self.lock:
                    self.data = dict(self.data, error=str(e))
            time.sleep(2)

    def refresh(self):
        main = SETTINGS["main"]
        start = time.time()
        try:
            bots = gw("GET", "/bots", timeout=6)
        except Exception:
            # A busy server PC sometimes takes a few seconds to answer: only a second miss in a row
            # (about 10 s without an answer) counts as offline.
            self.misses = getattr(self, "misses", 0) + 1
            if self.misses >= 2:
                updating = server_updating()
                # Not signed in to the game server yet (its zazuosu sign-in takes a few seconds at start): "Signing
                # in", not "Server offline" (user-reported 2026-11-13: every start showed the server offline).
                signing_in = not is_host() and not AUTH.get("token") and bool(zazuosu_token()) and ZAZUOSU.get("status") != "error"
                up_elsewhere = not updating and server_up_elsewhere()
                with self.lock:
                    self.data = {"online": False, "updating": updating, "embedded": EMBEDDED, "signingIn": signing_in,
                                 "serverUp": up_elsewhere, "down": None if updating or up_elsewhere else UPDATING.get("down"),
                                 "zazuosu": {k: ZAZUOSU[k] for k in ("status", "error")}, **hub_parts()}
            return
        self.misses = 0
        ms = int((time.time() - start) * 1000)
        online = set(gw("GET", "/players", timeout=3) or [])
        family = gw("GET", f"/families/{urllib.parse.quote(main)}", timeout=5) or {}
        # User-reported: a server that answers but can't read the group yet (still starting) showed a
        # made-up group (total level 0, next member at 100). Say it's starting instead.
        family_ready = bool(family) and not family.get("error")
        if not family_ready:
            family = {"main": main, "totalLevel": 0, "unlocked": 0, "nextUnlockAt": None, "clones": []}
        try:
            activities = http("GET", map_url() + "/api/activity", timeout=2) or {}
        except Exception:
            activities = {}
        bot_status = {b["name"]: b for b in bots or []}
        running = RUNNER.running()
        remote = self.share_running(running)
        server_runs = family.get("serverRuns") or {}
        characters = []
        names = [(main, "main", True)] + [(c["name"], f"member {c['index']}", c.get("unlocked", True))
                                         for c in family.get("clones", [])]
        # A member whose name a real player has plays under a hidden login name and shows its own.
        shown = {c["name"]: c.get("display") or c["name"] for c in family.get("clones", [])}
        family_state = None
        for name, role, unlocked in names:
            status = "online" if name in online else bot_status.get(name, {}).get("status", "offline")
            if not unlocked:
                status = "locked"
            entry = {"name": name, "display": shown.get(name, name), "role": role, "status": status, "unlocked": unlocked,
                     "activity": (activities.get(name) or {}).get("text"), "script": None,
                     "client": name.lower() in clients_open(), "clientFast": name.lower() in CLIENTS_OPEN["fast"]}
            if name in running:
                entry["script"] = running[name]["script"]
                entry["started"] = running[name]["started"]
            elif name.lower() in remote:
                entry["remote"] = remote[name.lower()]
            elif name.lower() in server_runs:
                # A run on the game server this hub didn't start (the server brought it back after an update, or the host
                # started it): shown exactly like this hub's own, Stop included (user-asked 2026-12-03).
                run = server_runs[name.lower()]
                entry["script"] = run.get("script")
                entry["started"] = run.get("started")
                entry["onServer"] = True
            if status == "offline":
                # On its way back (an update stopped it) or its script is logging it in: the card says so, not "offline"
                # (user-asked 2026-12-26, the same on the website).
                waiting = (family.get("returning") or {}).get(name.lower())
                if entry.get("script") or entry.get("remote") or waiting or name in RUNNER.resume:
                    entry["status"] = "logging_in"
                    entry["afterUpdate"] = bool(waiting) and not entry.get("script") and not entry.get("remote")
            # User-reported: an offline character kept its script's last line ("Thieving: No XP...")
            # for a few minutes after it stopped. Only show what it's doing while it does something.
            if status != "online" and not entry.get("script") and not entry.get("remote"):
                entry["activity"] = None
            if name in online:
                state = (gw("GET", f"/players/{urllib.parse.quote(name)}/state", timeout=3) or {}).get("state")
                if state:
                    p = state["player"]
                    hp = state["stats"].get("hitpoints", {})
                    entry.update({"x": p["x"], "z": p["z"], "plane": p["level"], "combat": p["combatLevel"],
                                  "total": p["totalLevel"], "hp": hp.get("level"), "maxHp": hp.get("base"),
                                  "runEnergy": p.get("runEnergy"), "stats": state["stats"],
                                  "inventory": state.get("inventory", []), "equipment": state.get("equipment", []),
                                  # The Character tab's quest list (user-requested), like the web page's.
                                  "quests": [{k: q.get(k) for k in ("name", "status", "quest_points", "members", "difficulty", "difficulty_rank",
                                                                "length", "length_rank", "released", "miniquest")}
                                             # The game's quests Bot Scape doesn't have yet, greyed out (user-reported
                                             # 2026-12-22: the list didn't match the game's quest tab).
                                             for q in (state.get("quests") or {}).get("list", []) + (state.get("quests") or {}).get("missing", [])],
                                  "collection": state.get("collection")})
                    XP.update(name, state["stats"])
                    family_state = family_state or state
            entry["xp"] = XP.report(name)
            characters.append(entry)
        overview = {
            "online": True, "ms": ms, "updateComing": update_coming(), "updating": updating_while_online(), **hub_parts(),
            "fastClient": fast_client().installed(ROOT) if fast_client() else {}, "main": main, "builtFor": main, "server": server_host(), "host": is_host(),
            "family": family, "familyReady": family_ready, "characters": characters, "autoClone": SETTINGS.get("auto_clone", False),
            "skills": family_state["stats"] if family_state else None,
            "bank": family_state["bank"] if family_state else None,
            "familyXp": family_xp([c["xp"] for c in characters]),
            "hasAccount": bool(read_env().get("PASSWORD")),
            "embedded": EMBEDDED, "zazuosu": {k: ZAZUOSU[k] for k in ("status", "error")},
            "editors": [{"id": e["id"], "name": e["name"]} for e in EDITORS], "aiTools": AI_TOOLS,
            "editor": SETTINGS.get("editor"),
            "update": UPDATE["latest"], "version": installed_version(),
            "updateIn": max(0, int(UPDATE["applyAt"] - time.time())) if UPDATE.get("applyAt") else None,
            "updateFailed": UPDATE.get("failed") if UPDATE["latest"] else None,
        }
        with self.lock:
            self.data = overview
        if family_ready:
            self.maybe_auto_clone(family)
        self.maybe_auto_aio(characters)

    # User-requested: a script another PC runs on one of your characters shows here too. Every hub
    # tells the server (the map server's /api/running) what it runs; what other PCs run comes back.
    def share_running(self, running):
        try:
            answer = http("POST", map_url() + "/api/running", {"pc": PC_NAME, "scripts": {
                n.lower(): {"script": r["script"], "started": r["started"]} for n, r in running.items()}}, timeout=2) or {}
            # Stop requests from a game client (its Stop on a "Running in the hub" card).
            for name in answer.get("stop", []) if isinstance(answer, dict) else []:
                who = next((n for n in running if n.lower() == name), None)
                if who:
                    RUNNER.held.add(who)
                    RUNNER.stop(who)
                    RUNNER.add(who, "Stopped from the game client", "stop")
            everyone = http("GET", map_url() + "/api/running", timeout=2) or {}
        except Exception:
            return {}
        if not isinstance(everyone, dict) or "error" in everyone:
            return {}
        return {n: r for n, r in everyone.items() if isinstance(r, dict) and r.get("pc") != PC_NAME}

    def maybe_auto_clone(self, family):
        if not SETTINGS.get("auto_clone", False) or time.time() < self.auto_clone_wait:
            return
        # -1: members need no levels (admin rule); don't add any automatically then.
        if family.get("unlocked", 0) < 0 or len(family.get("clones", [])) >= family.get("unlocked", 0):
            return
        taken = {(c.get("display") or c["name"]).lower() for c in family.get("clones", [])} | {SETTINGS["main"].lower()}
        for name in member_names(SETTINGS["main"], 30):
            if name.lower() in taken:
                continue
            result = gw("POST", f"/families/{urllib.parse.quote(SETTINGS['main'])}/clones", {"name": name.lower()},
                        timeout=15) or {}
            if not result.get("error"):
                RUNNER.add(None, f"{result.get('display') or result['name']} joined the group (member {result['index']})", "start")
                # User-asked 2026-12-11: the new member starts the AIO Quester (Auto quests) straight away.
                quester = next((s["id"] for s in list_scripts() if s.get("quester") and not s.get("locked")), None)
                if quester:
                    who = result["name"]
                    self.auto_aio_at[who] = time.time()
                    RUNNER.add(who, "Auto: starting the AIO Quester on the new member", "start")
                    error = RUNNER.run(who, quester, quests=[])
                    if error:
                        RUNNER.add(who, error, "error")
                return
        self.auto_clone_wait = time.time() + 600

    # User-requested: with Auto on, the group's members train by themselves: AIO starts on every unlocked
    # member that runs nothing, the leader too (user-requested 2026-11-08: the leader sat offline). A character
    # you stopped by hand stays stopped until you run something on it, one you play in a client is left alone;
    # one whose AIO ended is retried after 5 min.
    def maybe_auto_aio(self, characters):
        if not SETTINGS.get("auto_clone", False):
            return
        script = next((s["id"] for source in ("mine", "botscape") for s in list_scripts()
                       if s["source"] == source and s["name"].lower() == "aio" and not s.get("locked")), None)
        if script is None:
            return
        running = RUNNER.running()
        for c in characters:
            who = c["name"]
            if (not c.get("unlocked") or who in running or c.get("remote") or who in RUNNER.resume
                    or who in RUNNER.held or time.time() - self.auto_aio_at.get(who, 0) < 300):
                continue
            self.auto_aio_at[who] = time.time()
            if client_open_for(who):   # you're playing it yourself
                continue
            RUNNER.add(who, "Auto: starting AIO", "start")
            error = RUNNER.run(who, script)
            if error:
                RUNNER.add(who, error, "error")

    def get(self):
        with self.lock:
            data = dict(self.data)
        if data.get("online"):
            # Scripts can change between polls; report them fresh.
            running = RUNNER.running()
            for c in data.get("characters", []):
                r = running.get(c["name"])
                c["script"], c["started"] = (r["script"], r["started"]) if r else (None, None)
        data["scripts"] = list_scripts()
        data["aiScripts"] = ADMIN_HOOKS["ai_scripts"]() if "ai_scripts" in ADMIN_HOOKS else []
        data["clientSetup"] = CLIENT_SETUP["text"]
        data["votes"] = VOTES["votes"]
        data["main"] = SETTINGS["main"]
        # Signed in = a character with its password here. Not signed in but a zazuosu session is
        # saved (the server was offline when you logged in): connect it now.
        # A refused password shows the login page, unless the zazuosu sign-in is fetching the new one.
        signed_in = bool(SETTINGS["main"]) and bool(read_env().get("PASSWORD")) and (is_host() or EMBEDDED or not password_refused())
        # Never by switching to another character: a website-only sign-in goes with somebody else's.
        connects = bool(zazuosu_token()) and (not password_refused() or zazuosu_owns_main())
        if not signed_in and not EMBEDDED and not is_host() and connects and data.get("online"):
            threading.Thread(target=zazuosu_sign_in, daemon=True).start()
        data["signedIn"] = signed_in
        data["hasAccount"] = bool(read_env().get("PASSWORD"))   # also while the server is offline
        data["zazuosuPending"] = connects and not signed_in
        # Signed in as another character, its group not read yet: the page blurs the last one's (user-asked 2026-12-22:
        # the old character's group showed after signing in with a different one).
        data["switching"] = data["zazuosuPending"] or (data.get("online") is True and data.get("builtFor") != SETTINGS["main"])
        data["profile"] = {"name": PROFILE["name"] or SETTINGS["main"], "avatar": PROFILE["avatar"]}
        data["zazuosuSignedIn"] = bool(zazuosu_token())
        data["host"] = is_host()
        data["mapUrl"] = map_url() + "/map"
        return data


PC_NAME = f"{socket.gethostname()}:{os.getpid()}"   # this hub, in the scripts it reports
WORLD = World()


# --- actions -------------------------------------------------------------------------------------

def find_edge():
    for path in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(path).exists():
            return path
    return shutil.which("msedge")


def focus_client(who, server=None):
    """User-requested: a client already open as `who` comes to the front instead of opening another one.
    True if one was found. [server]: only a client on that server (its jav_config's host): the arena's practice fight
    on a test server found the live client open as the same character, brought it up and never opened one for the
    test server (user-reported 2026-12-14, "Practice fight doesn't open the client")."""
    root = str(ROOT).replace("'", "''")
    on = f" -and $_.CommandLine -like '*jav_config=http://{server.replace(chr(39), '')}:*'" if server else ""
    login = re.sub(r"[^A-Za-z0-9_ ]", "", who or "").lower()
    main = re.sub(r"[^A-Za-z0-9_ ]", "", SETTINGS.get("main", "")).lower()
    script = (
        "Add-Type -Name W -Namespace B -MemberDefinition '"
        "[DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(System.IntPtr h);"
        "[DllImport(\"user32.dll\")] public static extern bool ShowWindow(System.IntPtr h, int c);"
        "[DllImport(\"user32.dll\")] public static extern bool IsIconic(System.IntPtr h);"
        "[DllImport(\"user32.dll\")] public static extern void keybd_event(byte k, byte s, uint f, System.UIntPtr e);';"
        "$found = $false;"
        "Get-CimInstance Win32_Process -Filter \"Name='javaw.exe' or Name='java.exe'\" | "
        "? { $_.CommandLine -like '*botscape.root=" + root + "*'" + on + " } | % {"
        " $m = [regex]::Match($_.CommandLine, '-Dbotscape\.login=([^\s\"]*)');"
        " $l = if ($m.Success -and $m.Groups[1].Value) { $m.Groups[1].Value.ToLower() } else { '" + main + "' };"
        " if ($l -eq '" + login + "') { $h = (Get-Process -Id $_.ProcessId).MainWindowHandle;"
        "  if ($h -ne 0) { if ([B.W]::IsIconic($h)) { [B.W]::ShowWindow($h, 9) | Out-Null };"
        # Windows lets only the program in front bring another window up (the hub asks from a hidden PowerShell,
        # and the client stayed behind): an Alt press and release first lifts that lock.
        "   [B.W]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); [B.W]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero);"
        "   [B.W]::SetForegroundWindow($h) | Out-Null; $found = $true } } };"
        "if ($found) { 'yes' }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-c", script], capture_output=True, text=True,
                             timeout=20, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "yes" in out


CLIENT_LAUNCH = {"lock": threading.Lock(), "at": 0.0}
CLIENT_GAP = 10   # seconds between two clients starting


# User-requested 2026-11-11: named so players can tell what it does (it was CLIENT.bat).
CLIENT_BAT = "Open-RuneLite.bat"


def remove_old_client_bat():
    """Updates add files but never delete them, so installs from before the rename still have CLIENT.bat
    (which also only knew the local server): remove it, so players see just Open-RuneLite.bat."""
    if (ROOT / ".git").exists() or (ROOT / "SERVER.bat").exists():
        return  # a development folder: its files are the developer's
    try:
        (ROOT / "CLIENT.bat").unlink(missing_ok=True)
    except OSError:
        pass


# User-requested (2026-11-12): the first Play downloaded RuneLite for minutes with nothing on screen. The hub gets the
# client ready itself and says how far it is (the banner at the top of the hub).
CLIENT_SETUP = {"text": ""}
CLIENT_LIB = ROOT / "tools" / "runelite" / "lib"


def plugin_source_changed():
    """A git clone's plugin source differs from what its plugin jar was made from (launcher/build_plugin.py's stamp)."""
    src = ROOT / "client-plugin" / "src"
    if not src.is_dir():
        return False
    try:
        sys.path.insert(0, str(ROOT / "launcher"))
        import build_plugin
        stamp = build_plugin.STAMP.read_text(encoding="utf-8").strip() if build_plugin.STAMP.exists() else ""
        return stamp != build_plugin.source_hash()
    except Exception:  # noqa: BLE001 - can't tell: leave the plugin as it is
        return False
    finally:
        if sys.path and sys.path[0] == str(ROOT / "launcher"):
            sys.path.pop(0)


def refresh_client_scripts():
    """RuneLite's copy of the bank's script follows the bank's size (fetch_runelite.refresh_scripts). A client that is open
    or any other trouble leaves it for the next start."""
    try:
        sys.path.insert(0, str(ROOT / "launcher"))
        import fetch_runelite
        fetch_runelite.refresh_scripts()
    except (Exception, SystemExit):  # noqa: BLE001 - never in the way of opening the client
        pass
    finally:
        if sys.path and sys.path[0] == str(ROOT / "launcher"):
            sys.path.pop(0)


def prepare_client():
    """Download RuneLite and make the Bot Scape plugin if they're missing, showing progress. False if it failed."""
    steps = []
    if not (CLIENT_LIB / "botscape-injected-anyhost-client.jar").exists():
        steps.append(("fetch_runelite.py", "Downloading the game client"))
    else:
        refresh_client_scripts()
    # Missing, or a git clone whose plugin source changed with an update (build_plugin.py compares its stamp; a clone
    # kept the plugin it was installed with, 2026-12-06).
    if (ROOT / "launcher" / "build_plugin.py").exists() and (not (CLIENT_LIB / "botscape-plugin.jar").exists()
                                                             or plugin_source_changed()):
        steps.append(("build_plugin.py", "Making the Bot Scape plugin"))
    if not steps:
        return True
    python = sys.executable.replace("pythonw.exe", "python.exe")
    if not Path(python).exists():
        python = sys.executable
    for script, label in steps:
        CLIENT_SETUP["text"] = f"{label}…"
        last = ""
        try:
            proc = subprocess.Popen([python, "-u", str(ROOT / "launcher" / script)], cwd=ROOT, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                    creationflags=NO_WINDOW)
            for line in proc.stdout:
                last = line.strip() or last
                m = re.match(r"progress (\d+)/(\d+)", last)
                if m:
                    CLIENT_SETUP["text"] = f"{label}: {m.group(1)}/{m.group(2)}…"
            ok = proc.wait() == 0
        except OSError as e:
            ok, last = False, str(e)
        if not ok:
            CLIENT_SETUP["text"] = ""
            RUNNER.add(None, f"{label} failed: {last}", "stop")
            return False
    CLIENT_SETUP["text"] = "The game client is ready: opening it…"
    threading.Timer(20, lambda: CLIENT_SETUP.update(text="")).start()
    return True


def shown_name(who):
    """The name a group member shows: its login name is a hidden one ("g_ab12cd34")."""
    try:
        return next((c.get("display") or who for c in WORLD.data.get("characters") or [] if c["name"] == who), who)
    except Exception:  # noqa: BLE001 - no list yet
        return who


def open_client(character, only=False):
    """[only]: RuneLite was picked, so a Rust client open as them doesn't count."""
    if not only and focus_fast("osrs-rust.exe", character or SETTINGS.get("main", ""), server_host()):
        return None
    if focus_client(character or SETTINGS.get("main", ""), server_host()):
        return None
    bat = ROOT / CLIENT_BAT
    if not bat.exists():
        return f"The client isn't installed ({CLIENT_BAT} missing)."

    def launch():
        # User-reported: after an update only one of several clients came back, the others showed an
        # error. They all start RuneLite with the same profile folder at the same moment; one at a
        # time, CLIENT_GAP seconds apart, they don't trip over each other.
        with CLIENT_LAUNCH["lock"]:
            if not prepare_client():
                return
            wait = CLIENT_LAUNCH["at"] + CLIENT_GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            subprocess.Popen(["cmd", "/c", str(bat), SETTINGS["main"], character or "", server_host()], cwd=ROOT,
                             creationflags=NO_WINDOW)
            CLIENT_LAUNCH["at"] = time.time()
    threading.Thread(target=launch, daemon=True).start()
    RUNNER.add(character, "Opening the client" + (f" as {shown_name(character)}" if character else ""), "start")
    return None


FAST_CLIENT = {}


def fast_client():
    """launcher/fast_client.py, or None in an install that doesn't have it yet."""
    if "module" not in FAST_CLIENT:   # once: asked from several threads
        try:
            spec = importlib.util.spec_from_file_location("fast_client", ROOT / "launcher" / "fast_client.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except (ImportError, OSError):
            module = None
        FAST_CLIENT["module"] = module
    return FAST_CLIENT["module"]


def fast_client_loop():
    """Keeps the Rust client in fastclient/ the download's newest (fast_client.ensure), at the start and every half hour.
    Not in a development folder, which builds its own."""
    f = fast_client()
    if not f or (ROOT / "SERVER.bat").exists() or os.name != "nt":
        return
    while True:
        wait = 1800
        try:
            f.ensure(ROOT, MANIFEST_URL)
        except Exception:  # noqa: BLE001 - offline or the download is being replaced: again in a few minutes
            wait = 300
        time.sleep(wait)


def open_fast(character, only=False):
    """The Rust client, logged in as the character (every member of a group logs in with the group's password). One open
    as them already comes to the front instead, whichever client it is ([only]: just this one)."""
    f = fast_client()
    who = character or SETTINGS["main"]
    if not f:
        return "The Rust client isn't installed on this PC."
    if focus_fast(f.PLAY, who, server_host()) or (not only and focus_client(who, server_host())):
        return None
    error = f.start(ROOT, f.PLAY, server_host(), who, read_env().get("PASSWORD") or "")
    if not error:
        RUNNER.add(who, f"Opening the Rust client as {shown_name(who)}", "start")
    return error


def arena_open_fast(login, password, watch):
    """An arena fight in the Rust client (user-asked 2026-12-25: the arena opens it straight away): the spectator to
    watch, the game to fight yourself. False when it isn't installed (RuneLite opens then)."""
    f = fast_client()
    name = f and (f.WATCH if watch else f.PLAY)
    if not f or not f.find(ROOT, name):
        return False
    # The arena moves a character that's in already to the fight: its window just comes to the front.
    if focus_fast(name, login, server_host()):
        return True
    # The same lent character fights and watches, and it stays in after a fight: its other window closes.
    for pid, _, _ in fast_windows(f.PLAY if watch else f.WATCH, login, server_host()):
        f.close(pid)
    if watch:   # one spectator at a time, as with RuneLite's
        for pid, _, _ in fast_windows(name, None, server_host()):
            f.close(pid)
    if any(SPECTATOR_HOME.name in line for line, _, _ in client_windows()):
        arena_spectator_close()
    return f.start(ROOT, name, server_host(), login, password, lent=not watch) is None


def start_server():
    if not is_host():
        return "Only the computer that hosts the server can start it."
    log = open(ROOT / "server.log", "w", encoding="utf-8")
    subprocess.Popen(["cmd", "/c", str(ROOT / "SERVER.bat")], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                     creationflags=NO_WINDOW)
    python = sys.executable.replace("pythonw.exe", "python.exe")
    subprocess.Popen([python, str(ROOT / "launcher" / "config_server.py")], cwd=ROOT, creationflags=NO_WINDOW)
    RUNNER.add(None, "Starting the server (about 20 seconds)…", "start")
    return None


def stop_server():
    if not is_host():
        return "Only the computer that hosts the server can stop it."
    RUNNER.stop_all()
    gw("POST", "/admin/shutdown")
    RUNNER.add(None, "Server stopping (everyone online is saved)…", "stop")
    return None


def run_here(who, script, quests=(), method="", brain=None):
    """Run a script here, unless the game client or another hub already runs one on the character:
    two scripts on one character walk it back and forth (it happened, user-reported)."""
    other = next((c.get("remote") for c in WORLD.get().get("characters", []) if c["name"] == who and c.get("remote")), None)
    if other and who not in RUNNER.running():
        where = "the game client" if "game client" in str(other.get("pc", "")) else "another PC"
        RUNNER.add(who, f"Not started: {other.get('script')} already runs on {shown_name(who)} in {where} (stop it first)", "error")
        return f"{other.get('script')} already runs on {shown_name(who)} in {where}: stop it first."
    return RUNNER.run(who, script, [str(q)[:80] for q in (quests or []) if isinstance(q, str)][:80], str(method or ""),
                      bool(brain) if brain is not None else None)


def stop_everyone():
    """User-reported: STOP ALL left scripts running. It only stopped this hub's own; scripts a game
    client or another hub runs on the group's characters are asked to stop too (like each card's Stop)."""
    # User-reported (2026-11-11: "I press stop and it just keeps running"): every member stays stopped, not only the
    # ones running at that moment. Those waiting to come back after a server restart, or still starting, were left
    # out, so the resume list and Auto mode started them again.
    with WORLD.lock:
        members = [c["name"] for c in WORLD.data.get("characters", [])]
    with RUNNER.lock:
        RUNNER.held.update(set(RUNNER.procs) | set(RUNNER.resume) | set(members))
        RUNNER.resume.clear()
    RUNNER.stop_all()
    # The ones running elsewhere are asked in the background: the button answers right away.
    threading.Thread(target=stop_remote_members, daemon=True).start()
    return None


def restart_everyone():
    """User-requested: a Restart button next to STOP ALL. Every script this hub runs is stopped and started again
    with the same script, so they load an updated version (an AIO brain only reads its code when it starts)."""
    running = {who: RUNNER.scripts.get(who) for who in RUNNER.running()}
    running = {who: script for who, script in running.items() if script}
    if not running:
        return "Nothing is running here to restart."

    def again():
        RUNNER.stop_all()
        time.sleep(3)   # the logouts go through first
        for who, script in running.items():
            error = RUNNER.run(who, script)
            if error:
                RUNNER.add(who, error, "error")
    threading.Thread(target=again, daemon=True).start()
    return None


def stop_remote_members():
    try:
        everyone = http("GET", map_url() + "/api/running", timeout=3) or {}
    except Exception:
        everyone = {}
    group = {SETTINGS.get("main", "").lower()} | {n.lower() for n in member_names_known()}
    for name, run in (everyone.items() if isinstance(everyone, dict) else []):
        if isinstance(run, dict) and run.get("pc") != PC_NAME and name.lower() in group:
            RUNNER.held.add(name)
            try:
                http("POST", map_url() + "/api/stop", {"name": name.lower()}, timeout=3)
            except Exception:
                pass
    return None


def member_names_known():
    """The group's character names from the last character list the hub built."""
    try:
        return [c["name"] for c in (WORLD.data.get("characters") or [])]
    except Exception:
        return []


def stop_character(who):
    """Stop its script here, or (user-requested) ask the hub or game client that runs it elsewhere."""
    RUNNER.held.add(who)
    with RUNNER.lock:
        RUNNER.resume.pop(who, None)   # not brought back after a server restart either
    if who in RUNNER.running():
        RUNNER.stop(who)
        return None
    # A run on the game server this hub didn't start (serverRuns): the server stops it.
    with WORLD.lock:
        on_server = who.lower() in ((WORLD.data.get("family") or {}).get("serverRuns") or {})
    if on_server:
        answer = gw("POST", f"/bots/{urllib.parse.quote(who.lower())}/serverbot_stop", {}, timeout=10) or {}
        if answer.get("stopped"):
            RUNNER.add(who, "Stopped its script on the game server", "stop")
            return None
    try:
        http("POST", map_url() + "/api/stop", {"name": who.lower()}, timeout=3)
    except Exception:
        return "Couldn't reach the server to stop it."
    RUNNER.add(who, "Asked the other launcher/client to stop its script", "stop")
    return None


def name_group(body):
    """User-requested: the group's own name (shown on the highscores); blank clears it."""
    result = gw("POST", f"/families/{urllib.parse.quote(SETTINGS['main'])}/name",
                {"name": str(body.get("name", ""))}, timeout=15)
    if not result:
        return "The server didn't answer (is it updated and online?)"
    return result.get("error")


def rename_member(body):
    """User-requested: renames a group member. Its script is stopped and it's logged out first (the
    server only renames an offline member)."""
    old = str(body.get("character", "")).strip()
    new = re.sub(r" +", " ", str(body.get("name", "")).strip().lower())
    if not re.fullmatch(r"[a-z0-9_ ]{1,12}", new):
        return "Use 1-12 letters, digits, spaces or underscores."
    RUNNER.held.add(old)       # Auto mustn't start it again meanwhile
    RUNNER.stop(old, quiet=True)
    gw("POST", f"/bots/{urllib.parse.quote(old)}/logout")
    path = f"/families/{urllib.parse.quote(SETTINGS['main'])}/clones/{urllib.parse.quote(old)}/rename"
    error, login, before = None, new, shown_name(old)
    for _ in range(10):        # the logout takes a moment
        result = gw("POST", path, {"name": new}, timeout=15) or {}
        error = result.get("error")
        login = result.get("name") or new   # a member with a hidden login name keeps it
        if not error or "online" not in error:
            break
        time.sleep(1)
    if error:
        RUNNER.held.discard(old)
        return error
    RUNNER.held.discard(old)
    WORLD.auto_aio_at.pop(old, None)
    RUNNER.add(login, f"{before} is now called {new}", "start")
    return None


def setup_account(main, password):
    main = main.strip().lower()
    if not re.fullmatch(r"[a-z0-9_ ]{1,12}", main):
        return "Use 1-12 letters, digits, spaces or underscores."
    if not 4 <= len(password) <= 20:
        return "The password must be 4-20 characters."
    folder = bot_dir(main)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bot.env").write_text(f"BOT_USERNAME={main}\nPASSWORD={password}\n", encoding="utf-8")
    SETTINGS["main"] = main
    save_settings(SETTINGS)
    AUTH["token"] = None
    return None


# Live cursors (user-asked 2026-12-24): the page's cursor goes to the website (web_portal.py's /api/cursors) through one
# kept-open connection on its own thread, only the newest place each time (the mouse sends up to ~8 a second; a new
# HTTPS connection for each would be slow); the others' come back through /api/cursors/stream, passed straight on.
CURSOR_OUT = {"body": None}
WINTER = {"at": 0.0, "mode": "auto"}   # the monitor's Winter look, from the website (/api/winter)
CURSOR_WAKE = threading.Event()


def cursor_sender():
    import http.client
    conn = None
    while True:
        CURSOR_WAKE.wait()
        CURSOR_WAKE.clear()
        body, CURSOR_OUT["body"] = CURSOR_OUT["body"], None
        if body is None or not zazuosu_token():
            continue
        for _ in range(2):   # one retry on a fresh connection
            try:
                if conn is None:
                    conn = http.client.HTTPSConnection("zazuosu.com", timeout=8)
                conn.request("POST", "/osrs/api/cursors", body=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json", "X-BS-Token": zazuosu_token(), "User-Agent": "BotScape-hub"})
                conn.getresponse().read()
                break
            except Exception:  # noqa: BLE001 - offline or the connection closed: try once more, then the next move
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
        time.sleep(0.11)


threading.Thread(target=cursor_sender, name="cursors", daemon=True).start()


def post_cursor(body):
    CURSOR_OUT["body"] = body if isinstance(body, dict) else None
    CURSOR_WAKE.set()
    return None


ACTIONS = {
    "news": post_news,
    "cursors": post_cursor,
    "forum": lambda b: website("POST", "api/forum", b).get("error"),
    "run": lambda b: run_here(b["character"], b["script"], b.get("quests"), b.get("method"), b.get("brain")),
    "stop": lambda b: stop_character(b["character"]),
    "run-team": lambda b: [run_here(c["name"], b["script"], b.get("quests"), b.get("method"), b.get("brain")) for c in WORLD.get().get("characters", [])
                           if c.get("unlocked")] and None,
    "stop-all": lambda b: stop_everyone(),
    "restart-all": lambda b: restart_everyone(),
    "xp-reset": lambda b: XP.reset(b.get("character")),
    # A character out of the game (the member card's "Log out"). Was "logout" too, and the hub's own sign-out below
    # (same key) replaced it: logging a member out signed you out of the hub (user-reported 2026-11-11).
    "logout-character": lambda b: (RUNNER.stop(b["character"], quiet=True),
                         gw("POST", f"/bots/{urllib.parse.quote(b['character'])}/logout")) and None,
    "client": lambda b: open_client(b.get("character"), bool(b.get("only"))),
    "fast-client": lambda b: open_fast(b.get("character"), bool(b.get("only"))),
    "clone": lambda b: (lambda r: r.get("error"))(
        gw("POST", f"/families/{urllib.parse.quote(SETTINGS['main'])}/clones", {"name": b["name"].lower()},
           timeout=15) or {}),
    "rename": rename_member,
    "group-name": name_group,
    "settings": lambda b: (SETTINGS.update({k: v for k, v in b.items() if k == "auto_clone"}),
                           save_settings(SETTINGS), AUTH.update(token=None)) and None,
    "folder": lambda b: os.startfile(bot_dir()) and None,
    "vote-buy": buy_vote,
    # The vote link carries the character's name, so rsps.org's callback rewards the right one (as on the website).
    "vote": lambda b: webbrowser.open("https://rsps.org/server/botscape/vote/?callback="
                                      + urllib.parse.quote(SETTINGS["main"]) + "&username=" + urllib.parse.quote(SETTINGS["main"])) and None,
    "open-editor": open_in_editor,
    "script-option": set_script_option,
    "script-options": set_script_options,
    "update": update_now,
    "check-update": check_update,
    "open-terminal": open_terminal,
    "account": lambda b: setup_account(b.get("main", ""), b.get("password", "")),
    "logout": lambda b: logout(),
    "profile-avatar": set_avatar,
    "zazuosu-login": zazuosu_login,
    "arena-train": lambda b: arena_train(b),   # defined further down, with the AI Arena
    "arena-watch": lambda b: arena_watch(b),
    "arena-watch-stop": lambda b: arena_watch_stop(b),
    "arena-bot": lambda b: (arena_set_bot(b) or (ARENA_FOLLOW["now"].set(), None)[1]),   # another bot: it takes over
    "arena-queue": lambda b: arena_queue(b),
    "arena-active": lambda b: arena_active(b),
    # A tournament's sign-up (user-asked 2026-12-19): the bots ticked replace this account's entries.
    "arena-tournament-enter": lambda b: arena_call("POST", "/arena/tournament/enter", {"bots": list(b.get("bots") or [])[:10]}).get("error"),
    "arena-check-version": lambda b: (ARENA_FOLLOW["now"].set(), None)[1],
    "arena-practice": lambda b: arena_practice(b),
    "arena-script-start": lambda b: arena_start_script(b),
    "arena-script-stop": lambda b: arena_stop_script(b),
    "arena-copy-example": lambda b: arena_copy_example(b),
    "arena-edit": lambda b: arena_edit(b),
    "arena-rename": lambda b: arena_rename(b),
    "arena-new-ai": lambda b: arena_new_ai(b),
    "arena-ai-stop": lambda b: arena_ai_stop(b),
    "arena-delete": lambda b: arena_delete(b),
    "arena-watch-match": lambda b: arena_watch_match(b),
    "arena-challenge": lambda b: arena_challenge(b),
    "arena-bot-active": lambda b: arena_bot_active(b),
    "arena-spectator-warm": lambda b: arena_spectator_warm(b),
}


# --- AI Arena (branch claude/ai-ladder: a preview) ----------------------------------------------------
# Players train a PvP brain on their own PC (tools/ai: the GPU simulator) and upload it to a ranked ladder; the server
# fights the brains (one fight a match, Glicko-2 MMR, a fixed loadout a season). The training and the player's own
# brains here are real; the ladder (leaderboard, matches, rank) is sample data until the server side is built.

AI_DIR = ROOT / "tools" / "ai"


def _ai_ports():
    """This checkout's AI ports (.test-server.json, as tools/ai/common.py reads them): a worktree's beside main's."""
    try:
        cfg = json.loads((ROOT / ".test-server.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    return int(cfg.get("aiPvpPort", 7986)), int(cfg.get("aiApp", 7991))


ARENA_PVP_PORT, ARENA_TRAINER_PORT = _ai_ports()
ARENA_SEASON = {"number": 1, "name": "Moons NH", "loadout": "season1", "ground": "open ground", "ends": None}
# RuneScape's metals, Dragon on top (user-asked 2026-12-12).
ARENA_TIERS = [("Bronze", 0), ("Iron", 1100), ("Steel", 1250), ("Mithril", 1400), ("Adamant", 1550), ("Rune", 1700),
               ("Dragon", 1900)]


def arena_trainer_up():
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", ARENA_TRAINER_PORT)) == 0


def arena_brains():
    """This PC's PvP brains (tools/ai/models): pvp_<loadout> (unnamed) and pvp_<loadout>~<name> (named in Train my bot,
    user-asked 2026-12-13: the name is the bot's name). Each: how long it trained, when, its earlier saves. A brain's
    id for My bots is "<folder>:<model>" (pvp_latest, or an earlier save pvp_0252100k)."""
    out = []
    models = AI_DIR / "models"
    if not models.exists():
        return out
    import zipfile
    for d in sorted(models.glob("pvp_*")):
        latest = d / "pvp_latest.zip"
        if not latest.exists():
            continue
        loadout, _, name = d.name[4:].partition("~")
        try:
            steps = json.loads(zipfile.ZipFile(latest).read("data")).get("num_timesteps", 0)
        except Exception:  # noqa: BLE001 - a brain being saved right now
            steps = None
        pool = sorted((d / "pool").glob("*.zip"), reverse=True) if (d / "pool").exists() else []
        saves = [{"id": f"{d.name}:pvp_latest", "label": "newest", "steps": steps, "saved": latest.stat().st_mtime}]
        for f in pool:
            m = re.fullmatch(r"pvp_(\d+)k", f.stem)
            saves.append({"id": f"{d.name}:{f.stem}", "label": "earlier save", "steps": int(m.group(1)) * 1000 if m else None,
                          "saved": f.stat().st_mtime})
        # Its size as uploaded (brain.json, the plain-numbers file the server gets; user-asked 2026-12-16: "show how big
        # it is like 6mb/max allowed"): known once it has been exported (its first upload).
        exported = d / "brain.json"
        out.append({"folder": d.name, "loadout": loadout, "name": name, "steps": steps, "saved": latest.stat().st_mtime,
                    "pool": len(pool), "scripts": saves, "season": loadout == arena_season_id(),
                    "bytes": exported.stat().st_size if exported.exists() else None})
    return sorted(out, key=lambda b: (not b["season"], b["name"] == "", -(b["steps"] or 0)))


def arena_brain_parts(bid):
    """"<folder>:<model>" -> (folder path, loadout, brain name, model), or None when it isn't on this PC."""
    folder, _, model = str(bid or "").partition(":")
    if not re.fullmatch(r"pvp_[A-Za-z0-9_-]+(~[A-Za-z0-9 _-]{1,12})?", folder) or not re.fullmatch(r"pvp_[A-Za-z0-9_]+", model or ""):
        return None
    d = AI_DIR / "models" / folder
    if not ((d / f"{model}.zip").exists() or (d / "pool" / f"{model}.zip").exists()):
        return None
    loadout, _, name = folder[4:].partition("~")
    return d, loadout, name, model


_LIVE_SEASON = {"at": 0.0, "season": None}


def arena_live_season():
    """The arena server's running season (GET /arena/season: its number, name and loadout, as the arena's admin set
    it), asked again every minute; None while it doesn't answer."""
    if time.time() - _LIVE_SEASON["at"] > 60:
        s = arena_call("GET", "/arena/season", timeout=4)
        _LIVE_SEASON["at"] = time.time()
        if not s.get("error") and isinstance(s.get("loadout"), dict) and s.get("number"):
            _LIVE_SEASON["season"] = s
    return _LIVE_SEASON["season"]


def arena_season_id():
    """The running season's loadout id ("season1"): every bot fights with it, ranked or practice (user-asked
    2026-12-15: the loadout can't be changed, the arena's admin sets it per season)."""
    s = arena_live_season()
    return f"season{int(s['number'])}" if s else ARENA_SEASON["loadout"]


def arena_loadouts():
    """The running season's loadout, as a card (what the bot wears and carries): the server's, else this PC's copy
    (tools/ai/loadouts_pvp). Where the AI training is, the server's is kept there too (the trainer uses that file)."""
    sid = arena_season_id()
    live = arena_live_season()
    lo = live.get("loadout") if live else None
    path = AI_DIR / "loadouts_pvp" / f"{sid}.json"
    if lo:
        if arena_training():
            try:
                same = json.loads(path.read_text(encoding="utf-8")) == lo
            except (OSError, ValueError):
                same = False
            if not same:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(lo, indent=2), encoding="utf-8")
                except OSError:
                    pass
    else:
        try:
            lo = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    name = str(lo.get("name") or sid)
    title, _, detail = name.partition(": ")
    gear = [g for k in ("mage", "range", "melee", "spec", "spec2") for g in lo.get(k, [])]
    weapons = [g for g in gear if g in arena_weapon_names()]
    supplies = [f"{lo[k + '_count']} {lo[k]}" for k in ("food", "combo", "brew", "restore") if lo.get(k) and lo.get(k + "_count")]
    return [{"id": sid, "title": title if detail else sid, "detail": detail or name, "levels": lo.get("levels", {}),
             "spellbook": lo.get("spellbook", ""), "weapons": list(dict.fromkeys(weapons)), "supplies": supplies, "season": True,
             **arena_loadout_kit(lo, (live or {}).get("items") or {})}]


def arena_loadout_kit(lo, items):
    """The loadout as the bot has it when a fight starts (user-asked 2026-12-20: shown as the game's equipment, backpack
    and skills): "worn" {slot: name} (the shared gear and the starting style's), "inv" [[name, count]] in its 28 slots
    (the other styles' switches, the spec weapons, then the food, brews, restores and potions one a slot, the rune
    pouch). Only with the server's item slots (GET /arena/season "items"); else none, and the card shows the list."""
    if not items:
        return {}
    start = lo.get("start") or "mage"
    worn = {}
    # The shared gear, then the starting style's over it (its cape over the shared one).
    for name in list(lo.get("shared", [])) + list(lo.get(start, [])):
        slot = (items.get(name) or {}).get("slot")
        if isinstance(slot, int) and slot >= 0:
            worn[slot] = name
    on = set(worn.values())
    inv = []
    for style in ("shared", "mage", "range", "melee", "spec", "spec2"):
        for name in lo.get(style, []):
            if name not in on and name not in (n for n, _ in inv):
                inv.append([name, 1])
    for k in ("food", "combo", "brew", "restore"):
        if lo.get(k):
            inv += [[lo[k], 1]] * int(lo.get(k + "_count") or 0)
    for name, count in (lo.get("potions") or {}).items():
        inv += [[name, 1]] * int(count or 0)
    if lo.get("rune_pouch"):
        inv.append(["Rune pouch", 1])
    # The weapon's ammo (an atlatl's darts and the like) counts in its slot.
    ammo = worn.get(13)
    # Each item's id: the RuneLite picture when the wiki has none under its name (the moon armour, the book of darkness).
    ids = {n: (items.get(n) or {}).get("id") for n in set(worn.values()) | {n for n, _ in inv} if (items.get(n) or {}).get("id") is not None}
    return {"worn": {str(k): v for k, v in worn.items()}, "inv": inv[:28], "start": start, "ids": ids,
            "ammoCount": int(lo.get("ammo_count") or 0) if ammo else 0}


_ARENA_WEAPONS = []


def arena_weapon_names():
    """Every weapon's name (tools/ai/items_cache.json, by slot), to pick a loadout's weapons from its gear."""
    if not _ARENA_WEAPONS:
        try:
            _ARENA_WEAPONS.extend(json.loads((AI_DIR / "items_cache.json").read_text(encoding="utf-8")).get("weapon", []))
        except (OSError, ValueError):
            pass
    return set(_ARENA_WEAPONS)


def arena_bot():
    """The player's arena bot: its name, loadout and fight script (saved in settings.json); the host's AI brain too."""
    bot = dict(SETTINGS.get("arena_bot") or {})
    script = bot.get("script") or "example"
    # An AI bot ("ai/<folder>:<model>", only where the AI training is) whose brain is still there; else the example.
    if script.startswith("ai/") and not (arena_training() and arena_brain_parts(script[3:])):
        script = "example"
    elif not script.startswith(("mine/", "ai/")):
        script = "example"   # an AI brain's name from before fight scripts
    opponent = bot.get("opponent") or "basic"
    if opponent not in ("basic", "me") and not (arena_script_path(opponent) or Path("/nonexistent")).exists():
        opponent = "basic"   # its file is gone
    return {"name": bot.get("name", ""), "loadout": arena_season_id(),
            "script": script, "brain": bot.get("brain") if arena_brain_parts(bot.get("brain")) else "", "opponent": opponent}


def arena_set_bot(body):
    bot = arena_bot()
    if "name" in body:
        name = " ".join(str(body["name"]).split())
        if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", name):   # a game name's 12 at most: it's shown above the bot
            return "A bot's name is 1 to 12 letters, numbers, spaces, - or _."
        bot["name"] = name
    if "loadout" in body and body["loadout"] != arena_season_id():
        return "The loadout is the season's: the arena sets it."
    if "script" in body:
        sid = str(body["script"])
        if sid.startswith("ai/"):
            if not (arena_training() and arena_brain_parts(sid[3:])):
                return "That AI bot isn't on this PC."
        else:
            path = arena_script_path(sid)
            if path is None or not path.exists():
                return "That fight script isn't there."
        bot["script"] = sid
    if "opponent" in body:
        opp = str(body["opponent"])
        if opp not in ("basic", "me") and (arena_script_path(opp) is None or not arena_script_path(opp).exists()):
            return "That fight script isn't there."
        bot["opponent"] = opp
    if "brain" in body:
        if arena_brain_parts(body["brain"]) is None:
            return "That brain isn't on this PC."
        bot["brain"] = str(body["brain"])
    SETTINGS["arena_bot"] = bot
    save_settings(SETTINGS)
    return None


def arena_tier(mmr):
    name = ARENA_TIERS[0][0]
    for t, floor in ARENA_TIERS:
        if mmr >= floor:
            name = t
    return name


def arena_season_line(season, field):
    """The season as the AI Arena's header shows it, from the server: its number, its loadout's short name ("Moons
    NH" from "Season 1: Moons NH (50 Defence) with ..."), where the fights are (the arena field's place)."""
    full = str((season.get("loadout") or {}).get("name") or season.get("name") or "")
    short = full.split(": ", 1)[-1].split(" (")[0].split(" with ")[0].strip() or full
    place = str(field.get("place") or "").replace("_", " ").title()
    # The end date the arena's admin set (unix seconds; the page wants ms), and whether it has passed (ranked fights stopped).
    ends = season.get("ended") or season.get("endsAt")
    return {"number": season.get("number", 1), "name": short, "ground": place or "the arena",
            "ends": int(ends) * 1000 if ends else None, "ended": bool(season.get("ended"))}


ARENA_LAST = {"real": None, "at": 0.0}


def arena_real(live):
    """The real ladder from the arena's server (user-asked 2026-12-14: no more sample data): your card, the
    leaderboard, your matches and the tier spread, in the shapes the page draws. None: that server has no ladder
    yet (the page shows the sample, marked Preview). [live]: the fights running now (arena_live_fights)."""
    lad = arena_call("GET", "/arena/ladder", timeout=4)
    if lad.get("error") or "board" not in lad:
        return None
    card = arena_call("GET", "/arena/me", timeout=4)
    if card.get("error"):
        card = {}
    me_key = (SETTINGS.get("main") or "").lower()
    # Each fighting entry's match (a bot "<account>~<bot>", or an older one-bot account): the LIVE badges take you to it.
    fight_of = {str(n).lower().removesuffix("#2"): f.get("id") for f in live for n in (f.get("a_account"), f.get("b_account")) if n}
    fighting = set(fight_of)

    def steps(c):
        return (c.get("brain") or {}).get("steps")

    board = [{"rank": c.get("rank"), "brain": c.get("bot") or c.get("account"), "owner": c.get("account"),
              "mmr": c.get("mmr"), "tier": c.get("tier") or "Unranked", "wins": c.get("wins", 0), "losses": c.get("losses", 0),
              "streak": c.get("streak", 0), "steps": steps(c), "live": str(c.get("key") or c.get("account", "")).lower() in fighting,
              "liveMatch": fight_of.get(str(c.get("key") or c.get("account", "")).lower()),
              "mine": str(c.get("account", "")).lower() == me_key, "deleted": bool(c.get("deleted")),
              "paused": bool(c.get("paused")), "key": c.get("key")}
             for c in lad.get("board") or []]
    now = time.time()
    matches = []
    def owner_of(x):
        return str(x or "").lower().split("~")[0].removesuffix("#2")

    for m in card.get("matches") or []:
        side = 0 if owner_of(m.get("a")) == me_key else 1
        other = m.get("b") if side == 0 else m.get("a")
        names = m.get("names") or [m.get("a"), m.get("b")]
        mine_key = str(m.get("a") if side == 0 else m.get("b") or "").lower()
        won = None if not m.get("winner") else str(m.get("winner")).lower() == mine_key
        winner = m.get("winner") if won else None
        mmr, change = m.get("mmr") or [None, None], m.get("change") or [0, 0]
        dealt, hp = m.get("dealt") or [0, 0], m.get("hp") or [0, 0]
        outcome = m.get("outcome")
        how = ("time ran out" if outcome == "timeout" else "both fell" if outcome == "draw"
               else f"dealt {dealt[side]}, took {dealt[1 - side]} · {max(0, hp[side])} hp left" if won
               else f"dealt {dealt[side]}, took {dealt[1 - side]}")
        matches.append({"opponent": names[1 - side], "owner": owner_of(other), "opp_mmr": mmr[1 - side], "won": won,
                        "bot": names[side], "delta": change[side], "mmr": mmr[side], "ticks": m.get("ticks", 0),
                        "ago": max(0, int((now - (m.get("t") or now)) / 60)), "how": how,
                        # The fight report (yours, theirs) and both entries' keys (their profiles).
                        "id": f"{m.get('id')}-{m.get('t')}", "stats": [st[side], st[1 - side]] if len(st := m.get("stats") or []) == 2 else None,
                        "botKey": m.get("a") if side == 0 else m.get("b"), "oppKey": other})
    # The bot picked in My bots (its entry: the Live version card's version).
    picked_name = arena_script_name(arena_bot().get("script", ""))
    picked = next((b for b in card.get("bots") or [] if str(b.get("key")) == arena_entry(picked_name)), None)
    me = {"name": SETTINGS.get("main") or "you", "mmr": card.get("mmr", 1200), "tier": card.get("tier") or "Unranked",
          "rank": card.get("rank"), "wins": card.get("wins", 0), "losses": card.get("losses", 0), "draws": card.get("draws", 0),
          "placements": card.get("placements", 0), "placed": card.get("placed", False), "rd": card.get("rd", 0),
          "streak": card.get("streak", 0), "queued": bool(card.get("queued")), "queuedFor": card.get("queuedFor"),
          "active": bool(card.get("active")), "paused": bool(card.get("paused")), "nextIn": card.get("nextIn"),
          "fighting": any(str(b.get("key", "")).lower() in fighting for b in card.get("bots") or []),
          "brainSteps": (picked.get("brain") or {}).get("steps") if picked else (card.get("brain") or {}).get("steps"),
          "follows": str(arena_bot().get("script", "")).endswith(":pvp_latest"),
          # Every bot of yours on the ladder (user-asked 2026-12-15: "show the elo of all of them"), highest MMR first.
          "bots": [{"key": b.get("key"), "name": b.get("bot") or b.get("key"), "tier": b.get("tier") or "Unranked",
                    "mmr": b.get("mmr"), "wins": b.get("wins", 0), "losses": b.get("losses", 0), "draws": b.get("draws", 0),
                    "rank": b.get("rank"), "placed": b.get("placed"), "placements": b.get("placements", 0),
                    "active": bool(b.get("active")), "paused": bool(b.get("paused")), "queued": bool(b.get("queued")), "steps": steps(b),
                    "liveMatch": fight_of.get(str(b.get("key", "")).lower())} for b in card.get("bots") or [] if not b.get("deleted")]}
    spread = lad.get("spread") or {}
    season = arena_live_season()
    field = arena_call("GET", "/arena/field", timeout=4)
    # The tournament (user-asked 2026-12-19): sign-ups, the bracket, the result; none while the server has none.
    tour = arena_call("GET", "/arena/tournament", timeout=4)
    return {"season": arena_season_line(season, field) if season else ARENA_SEASON,
            "tournament": None if tour.get("error") else tour,
            "me": me, "board": board, "matches": matches, "live": [], "spread": spread,
            "players": card.get("players") or sum(spread.values()), "queuedAll": lad.get("queued", 0),
            "open": bool(lad.get("open"))}   # the server monitor's arena switch (the website's the same)


def arena_profile_shape(p, key, me_key):
    """A bot's profile (user-asked 2026-12-19, "make the pvp bot arena ladder even better"), in the page's shape: its
    card, MMR over time, head-to-heads, how it fights, and its matches as My matches draws them (seen from this bot)."""
    if p.get("error"):
        return {"error": p["error"]}
    now = time.time()
    key = str(p.get("key") or key).lower()
    matches = []
    for m in p.get("matches") or []:
        side = 0 if str(m.get("a", "")).lower() == key else 1
        other = m.get("b") if side == 0 else m.get("a")
        names = m.get("names") or [m.get("a"), m.get("b")]
        won = None if not m.get("winner") else str(m.get("winner")).lower() == key
        mmr, change = m.get("mmr") or [None, None], m.get("change") or [0, 0]
        dealt, hp = m.get("dealt") or [0, 0], m.get("hp") or [0, 0]
        outcome = m.get("outcome")
        how = ("time ran out" if outcome == "timeout" else "both fell" if outcome == "draw"
               else f"dealt {dealt[side]}, took {dealt[1 - side]} · {max(0, hp[side])} hp left" if won
               else f"dealt {dealt[side]}, took {dealt[1 - side]}")
        st = m.get("stats") or []
        matches.append({"opponent": names[1 - side], "owner": str(other or "").lower().split("~")[0].removesuffix("#2"),
                        "opp_mmr": mmr[1 - side], "won": won, "delta": change[side], "mmr": mmr[side], "ticks": m.get("ticks", 0),
                        "ago": max(0, int((now - (m.get("t") or now)) / 60)), "how": how,
                        "id": f"{m.get('id')}-{m.get('t')}", "stats": [st[side], st[1 - side]] if len(st) == 2 else None, "oppKey": other})
    return {"key": key, "name": p.get("bot") or key, "owner": p.get("account"), "mine": str(p.get("account", "")).lower() == me_key,
            "tier": p.get("tier") or "Unranked", "placed": p.get("placed"), "placements": p.get("placements", 0),
            "mmr": p.get("mmr"), "best": p.get("best"), "rank": p.get("rank"), "rd": p.get("rd"),
            "wins": p.get("wins", 0), "losses": p.get("losses", 0), "draws": p.get("draws", 0), "streak": p.get("streak", 0),
            "games": p.get("games", 0), "deleted": bool(p.get("deleted")), "steps": (p.get("brain") or {}).get("steps"),
            "avgDealt": p.get("avgDealt", 0), "avgTaken": p.get("avgTaken", 0), "avgTicks": p.get("avgTicks", 0),
            "style": p.get("style"), "series": p.get("series") or [], "vs": p.get("vs") or [], "matches": matches}


def arena_profile(key):
    key = str(key or "").strip().lower()[:60]
    if not key:
        return {"error": "No bot named."}
    return arena_profile_shape(arena_call("GET", "/arena/bot/" + urllib.parse.quote(key, safe="~"), timeout=5), key,
                               (SETTINGS.get("main") or "").lower())


# Find a match (user-asked 2026-12-14): queued with your bot; when its ranked match starts, you're taken in to watch.
ARENA_QUEUE = {"watch": False}


def arena_queue(body):
    """Joins the ranked queue with My bots: its brain uploaded (an AI bot) or its fight script started (it answers the
    fight from this PC), then the server's queue. The match is watched in the game once it starts (arena_state)."""
    if body.get("leave"):
        ARENA_QUEUE["watch"] = False
        r = arena_call("POST", "/arena/queue", {"leave": True})
        return r.get("error")
    bot = arena_bot()
    if bot["script"].startswith("ai/"):
        err = arena_upload_brain(bot["script"][3:])
        arena_stop_script({}, 1)   # the server fights the AI bot: no script of ours on side 1
    else:
        err = arena_start_script({}) or arena_wait_ready(1)
    if err:
        return err
    r = arena_call("POST", "/arena/queue", {"name": arena_script_name(bot["script"])})
    if r.get("error"):
        return r["error"]
    if not ARENA_QUEUE["watch"]:
        ARENA_QUEUE["watch"] = True
        threading.Thread(target=arena_queue_wait, daemon=True).start()
    return None


def arena_bot_active(body):
    """One of your bots on or off the ladder (user-asked 2026-12-20: "set my characters active so it doesnt take cpu
    usage if dont want"). On: it's picked and made active (a scripted one's script starts on this PC; an AI one's brain
    goes up, the server runs it). Off: paused on the server (bots are active by default otherwise) and, a scripted one,
    its script stopped, so this PC runs nothing for it."""
    name = str(body.get("bot") or "")
    sid = str(body.get("script") or "")
    if not name:
        return "Which bot?"
    if sid.startswith("srv/"):
        # An AI bot on the server only (trained on another PC): on or off there; nothing runs on this PC either way.
        return arena_call("POST", "/arena/active", {"active": bool(body.get("active")), "bot": name, "name": name}).get("error")
    if body.get("active"):
        bot = dict(SETTINGS.get("arena_bot") or {})
        if sid:
            bot["script"] = sid
            SETTINGS["arena_bot"] = bot
            save_settings(SETTINGS)
        return arena_active({"active": True})
    err = arena_call("POST", "/arena/active", {"active": False, "bot": name}).get("error")
    if err:
        return err
    if sid.startswith("mine/") and ARENA_FIGHT.get("script") == sid:
        # A fight it's in now is played to the end (user-asked 2026-12-21): the server gives a paused bot no new
        # match, and its script stops once it's back in the lobby. Resume before that keeps it running.
        ARENA_FIGHT["stop_after"] = sid
        threading.Thread(target=arena_stop_after_fight, args=(sid, arena_entry(name)), daemon=True).start()
    return None


def arena_stop_after_fight(sid, entry):
    """A paused scripted bot's script: stopped once [entry] is in no running fight (checked every 3 s, 15 min at most)."""
    entry = str(entry or "").lower()
    for _ in range(300):
        if ARENA_FIGHT.get("stop_after") != sid:
            return   # resumed, or another bot's script took over
        live = arena_live_fights()
        if not any(entry in (str(f.get("a_account") or "").lower().removesuffix("#2"), str(f.get("b_account") or "").lower().removesuffix("#2"))
                   for f in live):
            break
        time.sleep(3)
    if ARENA_FIGHT.get("stop_after") == sid and ARENA_FIGHT.get("script") == sid:
        ARENA_FIGHT["stop_after"] = None
        arena_stop_script({}, 1)


def arena_active(body):
    """Sets My bots active (user-asked 2026-12-15): it keeps finding ranked matches by itself, without anyone watching.
    The bot's brain is uploaded (an AI bot: the server runs it, the hub can be closed) or its fight script started
    (it answers from this PC while the hub is open). Off: no new matches."""
    if not body.get("active"):
        return arena_call("POST", "/arena/active", {"active": False}).get("error")
    bot = arena_bot()
    name = arena_script_name(bot["script"])
    if bot["script"].startswith("ai/"):
        err = arena_upload_brain(bot["script"][3:], why="set active", bot=name)
    else:
        err = arena_start_script({}) or arena_wait_ready(1)
    if err:
        return err
    return arena_call("POST", "/arena/active", {"active": True, "name": name, "bot": name}).get("error")


# The active bot plays its newest version, when it's a better one (user-asked 2026-12-15: "automatically update the
# latest version when you get a better version out"): an AI bot picked as its newest save (":pvp_latest"), every
# FOLLOW_STEPS steps of training, plays FOLLOW_FIGHTS fights against the live version in the simulator (versus.py)
# and goes up only with FOLLOW_SCORE or more. An earlier save picked in My bots stays as it is.
ARENA_MAX_BOTS = 5   # the server's ArenaLadder.MAX_ACTIVE


def arena_slug(name):
    """A bot's name as its ladder entry's key (the server's ArenaScripts.slug)."""
    return re.sub(r"[^a-z0-9_-]", "", str(name).strip().lower().replace(" ", "_"))[:12]


def arena_entry(name):
    return f"{(SETTINGS.get('main') or '').lower()}~{arena_slug(name)}"


def arena_my_ai_bots():
    """This PC's named AI bots of the running season with a save, the newest training first, at most ARENA_MAX_BOTS:
    the ones that play ranked (user-asked 2026-12-15: "1 player can have multiple bots", each its own MMR)."""
    if not arena_training():
        return []
    bots = [b for b in arena_brains() if b.get("season") and b.get("name") and b.get("steps")]
    return sorted(bots, key=lambda b: -(b.get("saved") or 0))[:ARENA_MAX_BOTS]


FOLLOW_STEPS = 25_000_000
FOLLOW_FIGHTS = 4000
FOLLOW_SCORE = 0.55
ARENA_FOLLOW = {"testing": None, "error": None, "at": 0.0, "now": threading.Event()}


def arena_follow_once():
    """Each AI bot on the ladder: its newest save against its live version; uploaded when better (FOLLOW_SCORE)."""
    card = arena_call("GET", "/arena/me", timeout=6)
    if card.get("error"):
        return
    entries = {b.get("key"): b for b in card.get("bots") or []}
    for b in arena_my_ai_bots():
        e = entries.get(arena_entry(b["name"]))
        if e and e.get("active"):
            arena_follow_bot(b, int((e.get("brain") or {}).get("steps") or 0))


def arena_follow_bot(b, live_steps):
    folder = AI_DIR / "models" / b["folder"]
    cand = folder / "pvp_arena_candidate.zip"
    shutil.copy(folder / "pvp_latest.zip", cand)   # the trainer rewrites pvp_latest every 2 minutes
    steps = arena_zip_steps(cand)
    if steps is None:
        return
    tested = max([live_steps] + [r.get("steps") or 0 for r in arena_versions(folder)])
    if steps - tested < FOLLOW_STEPS and not ARENA_FOLLOW.get("forced"):
        return
    live = folder / "pvp_arena_live.zip"
    if not live.exists() or arena_zip_steps(live) != live_steps:
        # No copy of the live version here (uploaded before this, or from another PC): this one goes up as it is.
        err = arena_upload_brain(f"{folder.name}:pvp_arena_candidate", why="first", bot=b["name"])
        ARENA_FOLLOW.update(error=err, at=time.time())
        return
    ARENA_FOLLOW.update(testing={"steps": steps, "vs": live_steps, "since": time.time(), "bot": b["name"]})
    try:
        py = shutil.which("python") or sys.executable
        r = subprocess.run([py, str(AI_DIR / "versus.py"), str(cand), str(live), "--fights", str(FOLLOW_FIGHTS), "--json"],
                           cwd=AI_DIR, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=600)
        score = float(json.loads((r.stdout.strip().splitlines() or ["{}"])[-1])["score"])
    except Exception as e:  # noqa: BLE001 - the test didn't run: try again next time
        ARENA_FOLLOW.update(testing=None, error=f"The version test didn't run: {e}", at=time.time())
        return
    ARENA_FOLLOW.update(testing=None)
    if score >= FOLLOW_SCORE:
        err = arena_upload_brain(f"{folder.name}:pvp_arena_candidate", why="better", score=score, vs=live_steps, bot=b["name"])
        ARENA_FOLLOW.update(error=err, at=time.time())
    else:
        arena_note_version(folder, {"steps": steps, "live": False, "score": score, "vs": live_steps, "why": "not better"})
        ARENA_FOLLOW.update(error=None, at=time.time())


def arena_auto_active():
    """Your bots play ranked by themselves (user-asked 2026-12-15: "always active"; "1 player can have multiple bots"):
    each named AI bot of the season (up to 5, the newest training first) goes up as its own ladder entry (the server
    makes it active unless you paused it); the scripted bot picked in My bots (yours, never the example) too, its
    script started on this PC. An entry already up keeps its live version (newer saves only when better)."""
    card = arena_call("GET", "/arena/me", timeout=6)
    if card.get("error"):
        return
    entries = {b.get("key"): b for b in card.get("bots") or []}
    for b in arena_my_ai_bots():
        have = entries.get(arena_entry(b["name"]))
        if have and (have.get("active") or have.get("paused")):
            continue
        err = arena_upload_brain(f"{b['folder']}:pvp_latest", why="set active", bot=b["name"])
        if err:
            ARENA_FOLLOW.update(error=f"Couldn't put {b['name']} on the ladder: {err}", at=time.time())
    sid = str(arena_bot().get("script") or "")
    if sid.startswith("mine/"):
        name = arena_script_name(sid)
        have = entries.get(arena_entry(name))
        if have and have.get("paused"):
            return
        if not (have and have.get("active")) or not arena_fight_running():
            err = arena_active({"active": True})
            if err:
                ARENA_FOLLOW.update(error=f"Couldn't make {name} active: {err}", at=time.time())


def arena_follow_latest():
    """Every 2 minutes (or at once with Check now), while the hub runs; the first look 15 s after the hub starts."""
    first = True
    while True:
        ARENA_FOLLOW["now"].wait(15 if first else 120)
        first = False
        try:
            arena_auto_active()
        except Exception as e:  # noqa: BLE001 - never stop
            ARENA_FOLLOW.update(error=str(e), at=time.time())
        forced = ARENA_FOLLOW["now"].is_set()
        ARENA_FOLLOW["now"].clear()
        ARENA_FOLLOW["forced"] = forced
        try:
            arena_follow_once()
        except Exception as e:  # noqa: BLE001 - never stop following
            ARENA_FOLLOW.update(testing=None, error=str(e), at=time.time())


def arena_follow_state():
    """The active AI bot's versions for the hub (the Live version card): its list, a test running, the last error."""
    sid = arena_bot()["script"]
    parts = arena_brain_parts(sid[3:]) if sid.startswith("ai/") else None
    if parts is None:
        return None
    return {"bot": parts[2] or "(unnamed)", "follows": sid.endswith(":pvp_latest"), "versions": arena_versions(parts[0])[:12],
            "testing": ARENA_FOLLOW["testing"], "error": ARENA_FOLLOW["error"], "every": FOLLOW_STEPS, "fights": FOLLOW_FIGHTS,
            "needs": FOLLOW_SCORE, "newest": arena_zip_steps(parts[0] / "pvp_latest.zip")}


def arena_queue_wait():
    """While queued (any tab of the hub): every 5 s, is your ranked match on? Then in to watch it, once."""
    misses = 0
    while ARENA_QUEUE["watch"]:
        time.sleep(5)
        live = arena_live_fights()
        mine = next((f for f in live if f.get("mine") and f.get("rated")), None)
        if mine:
            ARENA_QUEUE["watch"] = False
            arena_watch_match({"match": mine["id"]})
            return
        card = arena_call("GET", "/arena/me", timeout=4)
        if not card.get("error") and not card.get("queued"):
            misses += 1   # out of the queue and no match of ours: matched a moment ago, or left
            if misses >= 3:
                ARENA_QUEUE["watch"] = False
        else:
            misses = 0


def arena_sample():
    """The ladder's sample data (made-up brains and players) so the tab can be seen before the server has a ladder."""
    import random
    rng = random.Random(20261212)
    names = ["FreezeFrame", "ClawMachine", "BloodBarrager", "TickPerfect", "MoonWalker", "SpecSnipe", "IceQueen",
             "PrayFlick", "KaramKombo", "AtlatlAndy", "Macuahuitl", "NoBrewBob", "DoorDasher", "SharkTank",
             "EclipseEnjoyer", "BlueMoonRise", "Splashless", "FrozenFury", "OneTickTom", "RestoreRanger"]
    owners = ["ironforge", "featherpk", "mossbeard", "lunarpk", "tickmancer", "frostbyte", "dragonclaw", "nhkid",
              "moonstruck", "spellslinger", "voidwalker", "brewmaster", "rngesus", "pkpanda", "sharkbait", "zerk",
              "ancientpk", "bloodmoon", "atlatlfan", "gmauler"]
    board = []
    mmr = 2140
    for i, (n, o) in enumerate(zip(names, owners)):
        mmr -= rng.randint(18, 70)
        games = rng.randint(14, 160)
        wins = int(games * min(0.85, 0.38 + mmr / 4500 + rng.uniform(-0.05, 0.05)))
        board.append({"rank": i + 1, "brain": n, "owner": o, "mmr": mmr, "tier": arena_tier(mmr), "wins": wins,
                      "losses": games - wins, "streak": rng.choice([-3, -1, 1, 2, 3, 5, 0]), "steps": rng.randint(80, 4200) * 1_000_000,
                      "live": i in (1, 4, 9)})
    me = SETTINGS.get("main") or "you"
    matches = []
    for k, (vs, won, delta, ticks) in enumerate([(board[7], True, 24, 188), (board[5], False, -17, 241), (board[11], True, 19, 132),
                                                 (board[3], False, -11, 302), (board[14], True, 26, 97)]):
        matches.append({"opponent": vs["brain"], "owner": vs["owner"], "opp_mmr": vs["mmr"], "won": won, "delta": delta,
                        "ticks": ticks, "ago": [6, 21, 48, 95, 180][k], "how": rng.choice(
                            ["froze them, claws spec", "outlasted them: 4 sharks left", "blood barrage healed through",
                             "kept range from 6 tiles"] if won else
                            ["frozen and specced at 40 hp", "ran out of food first", "never got in melee range",
                             "out of prayer at the end"])})
    live = [{"a": board[1]["brain"], "a_owner": board[1]["owner"], "b": board[4]["brain"], "b_owner": board[4]["owner"],
             "hp": [64, 81], "tick": 143},
            {"a": board[9]["brain"], "a_owner": board[9]["owner"], "b": board[12]["brain"], "b_owner": board[12]["owner"],
             "hp": [22, 47], "tick": 260}]
    spread = {t: 0 for t, _ in ARENA_TIERS}
    dragons = sum(1 for r in board if r["tier"] == "Dragon")
    for _ in range(412 - dragons):
        spread[arena_tier(min(1899, int(rng.gauss(1300, 230))))] += 1
    spread["Dragon"] += dragons   # only the board's top ones are Dragon
    return {"me": {"name": me, "brain": "my moons brain", "mmr": 1512, "tier": arena_tier(1512), "rank": 37, "wins": 23,
                   "losses": 17, "placements": 5, "placed": 5, "rd": 74, "streak": 1},
            "board": board, "matches": matches, "live": live, "spread": spread, "players": 412}


# Watching your own bot fight (user-asked 2026-12-12: "when I queue to ranked games users really wanna see their bot
# fight"): until the ladder runs matches on the live server, the brain fights on this PC's test server
# (tools/ai/watch_pvp.py, normal speed) and the game client opens there, next to the fight.
ARENA_WATCH = {"proc": None, "status": "", "loadout": "", "opponent": "", "error": ""}


def arena_watching():
    p = ARENA_WATCH["proc"]
    return bool(ARENA_WATCH["status"]) and (p is None or p.poll() is None)


def arena_watch(body):
    if not (AI_DIR / "watch_pvp.py").exists():
        return "AI training isn't installed on this PC yet."
    parts = arena_brain_parts(body.get("brain"))
    if parts is None:
        return "Pick a brain first (My bots > AI brain)."
    folder, loadout, brain_name, model = parts
    opponent = str(body.get("opponent") or "random")
    if opponent == "older":   # its newest saved copy in the pool: does it beat its past self?
        pool = sorted((folder / "pool").glob("*.zip"))
        opponent = pool[-1].stem if pool else "random"
    elif opponent not in ("random", "pvp_latest"):
        opponent = "random"
    arena_watch_stop({})
    ARENA_WATCH.update(status="Starting the test server (the first time it builds: about 10 minutes)...",
                       loadout=loadout, opponent=opponent, error="", proc=None)
    py = shutil.which("python") or sys.executable

    def run():
        r = subprocess.run([py, str(AI_DIR / "server.py")], cwd=ROOT, capture_output=True, text=True,
                           creationflags=NO_WINDOW)
        if r.returncode != 0 or not ARENA_WATCH["status"]:
            ARENA_WATCH.update(status="", error=(r.stdout + r.stderr).strip().splitlines()[-1:] and
                               (r.stdout + r.stderr).strip().splitlines()[-1] or "The test server didn't start.")
            return
        # Its output goes to a log: the fight never ends by itself, so when it does, the hub shows the last line (why).
        (AI_DIR / "runs").mkdir(exist_ok=True)
        log = open(AI_DIR / "runs" / "watch.log", "w", encoding="utf-8")
        ARENA_WATCH["proc"] = subprocess.Popen(
            [py, "-u", str(AI_DIR / "watch_pvp.py"), "--loadout", loadout, "--brain", brain_name, "--model", model,
             "--opponent", opponent],
            cwd=AI_DIR, creationflags=NO_WINDOW, stdout=log, stderr=subprocess.STDOUT)
        ARENA_WATCH["status"] = "fighting"
        # The client logs in by itself as the watcher, which shows the bot (AI-WATCH-CLIENT.bat); else the plain spectate.
        spectate = ROOT / "AI-WATCH-CLIENT.bat"
        if not spectate.exists():
            spectate = ROOT / "SPECTATE-TEST.bat"
        # One watch client: a second press doesn't open another (it would fight the first for the ports).
        query = ("@(Get-CimInstance Win32_Process -Filter \"Name='javaw.exe'\" | "
                 "? { $_.CommandLine -like '*botscape.login=aiview*' }).Count")
        try:
            open_already = int(subprocess.run(["powershell", "-NoProfile", "-c", query], capture_output=True, text=True,
                                              timeout=20, creationflags=NO_WINDOW).stdout.strip() or 0) > 0
        except (OSError, ValueError, subprocess.SubprocessError):
            open_already = False
        if spectate.exists() and not open_already:
            subprocess.Popen(["cmd", "/c", str(spectate)], cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    threading.Thread(target=run, daemon=True).start()
    return None


def arena_watch_ended():
    """Why the watched fight stopped by itself: the last line watch_pvp.py wrote (runs/watch.log)."""
    try:
        lines = [ln.strip() for ln in (AI_DIR / "runs" / "watch.log").read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        lines = []
    last = lines[-1] if lines else "it ended without a word"
    if "Connection" in last or "timed out" in last or "refused" in last:
        last += " (the test server may be busy with Bot Arena matches: try again when they're over)"
    return f"The fight stopped: {last[:300]}"


def arena_watch_stop(body):
    p = ARENA_WATCH["proc"]
    if p is not None and p.poll() is None:
        p.terminate()
    ARENA_WATCH.update(proc=None, status="")
    return None


# What the arena's page is loading now (user-asked 2026-12-20: "show like more detailed what we are loading... and
# progress"): arena_state's steps in order, the one running and how long each took; GET /api/arena-progress.
ARENA_STEPS = ["Checking the GPU trainer", "Your watch window", "Fights on the arena's server", "The ladder, your rank and matches",
               "Your AI brains", "Your fight scripts", "Training on this PC", "Code editors", "The season's loadouts and your bot",
               "The AI Tools' state"]
ARENA_PROGRESS = {"step": 0, "label": "", "started": 0.0, "at": 0.0, "took": []}


def arena_step(i):
    now = time.time()
    if i == 0:
        ARENA_PROGRESS.update(started=now, took=[])
    elif ARENA_PROGRESS["took"] is not None:
        ARENA_PROGRESS["took"].append(round(now - ARENA_PROGRESS["at"], 2))
    ARENA_PROGRESS.update(step=i, label=ARENA_STEPS[i] if i < len(ARENA_STEPS) else "Done", at=now)


# The steps the page lists: not the trainer's and the AI ones (user-asked 2026-12-20: "no need to show the trainers and
# gpu stuff"); they still run (and are quick where there's no training).
# Nor "Code editors" (user-asked 2026-12-20: "I dont think we need to load those"): the list is found when the hub
# starts; Open asks "Open with" once and remembers it.
ARENA_STEPS_HIDDEN = {0, 4, 6, 7, 9}


def arena_progress():
    p = ARENA_PROGRESS
    shown = [i for i in range(len(ARENA_STEPS)) if i not in ARENA_STEPS_HIDDEN]
    took = list(p["took"])
    return {"steps": [ARENA_STEPS[i] for i in shown], "step": sum(1 for i in shown if i < p["step"]),
            "took": [took[i] for i in shown if i < len(took)],
            "now": round(time.time() - p["at"], 1) if p["at"] else 0,
            "total": round(time.time() - p["started"], 1) if p["started"] else 0}


def arena_state():
    arena_step(0)
    if arena_training():
        arena_trainer_outdated()   # an idle trainer on older code goes; Open the GPU trainer starts the new one
    arena_step(1)
    watching = arena_watching()
    if not watching and ARENA_WATCH["status"] == "fighting":
        ARENA_WATCH["status"] = ""
        ARENA_WATCH["error"] = arena_watch_ended()
    arena_step(2)
    live = arena_live_fights()
    arena_step(3)
    real = arena_real(live)
    # The server not answering for a moment (a restart): the last real ladder, marked, never the sample data
    # (user-asked 2026-12-15: "what is happening..?" when the sample showed during a restart).
    if real is not None:
        ARENA_LAST.update(real=real, at=time.time())
    elif ARENA_LAST["real"] is not None:
        real = dict(ARENA_LAST["real"], offline=int(time.time() - ARENA_LAST["at"]))
    else:
        # Never reached yet (the hub just started while the server is down): an empty ladder saying so, not the
        # made-up sample (user-reported 2026-12-15: the sample showed again after a restart).
        sample = arena_sample()
        real = dict(sample, board=[], matches=[], live=[], players=0, queuedAll=0, offline=-1,
                    spread={t: 0 for t, _ in ARENA_TIERS},
                    me=dict(sample["me"], brain="", mmr=0, tier="Unranked", rank=None, wins=0, losses=0, draws=0,
                            streak=0, bots=[], active=False, queued=False))
    arena_step(4)
    brains = arena_brains() if arena_training() else []
    arena_step(5)
    scripts, fight = arena_fight_scripts(), arena_fight_state()
    arena_step(6)
    ai_training, ai_devices = arena_ai_training(), arena_ai_devices()
    trainer = {"installed": (AI_DIR / "pvp_gpu_app.py").exists(), "up": arena_trainer_up(), "url": f"http://127.0.0.1:{ARENA_TRAINER_PORT}"}
    follow = arena_follow_state() if arena_training() else None
    arena_step(7)
    editors = [{"id": e["id"], "name": e["name"]} for e in EDITORS]
    arena_step(8)
    loadouts, bot, season = arena_loadouts(), arena_bot(), arena_live_season() or {}
    arena_step(9)
    inferno = ADMIN_HOOKS["arena"]() if "arena" in ADMIN_HOOKS else None
    arena_step(len(ARENA_STEPS))
    return {"preview": real is None,
            "watch": {"on": watching, "status": ARENA_WATCH["status"], "loadout": ARENA_WATCH["loadout"],
                      "opponent": ARENA_WATCH["opponent"], "error": ARENA_WATCH["error"]}, "season": ARENA_SEASON, "tiers": [{"name": t, "from": f} for t, f in ARENA_TIERS],
            "brains": brains, "training": arena_training(),
            "fightScripts": scripts, "fight": fight, "liveFights": live, "playerFights": ARENA_PLAYER_FIGHTS["list"],
            "aiTraining": ai_training, "aiDevices": ai_devices,
            "editors": editors, "editor": SETTINGS.get("editor"),
            "loadouts": loadouts, "bot": bot, "trainer": trainer,
            "follow": follow,
            "inferno": inferno,
            "maxBrainBytes": season.get("maxBrainBytes"),
            "maxBots": ARENA_MAX_BOTS,
            **(real or arena_sample())}


def arena_tools_state():
    """What AI Tools' pages (launcher/admin) read, without the arena's server, ladder, fight scripts and loadouts
    (user-reported 2026-12-22: opening the Inferno brain listed the Bot Arena's loading steps and waited for them)."""
    if arena_training():
        arena_trainer_outdated()
    trainer = {"installed": (AI_DIR / "pvp_gpu_app.py").exists(), "up": arena_trainer_up(), "url": f"http://127.0.0.1:{ARENA_TRAINER_PORT}"}
    return {"season": ARENA_SEASON, "tiers": [{"name": t, "from": f} for t, f in ARENA_TIERS],
            "brains": arena_brains() if arena_training() else [], "training": arena_training(),
            "aiTraining": arena_ai_training(), "aiDevices": arena_ai_devices(), "trainer": trainer,
            "follow": arena_follow_state() if arena_training() else None,
            "editors": [{"id": e["id"], "name": e["name"]} for e in EDITORS], "editor": SETTINGS.get("editor"),
            "inferno": ADMIN_HOOKS["arena"]() if "arena" in ADMIN_HOOKS else None}


ARENA_TRAINER_CHECK = {"at": 0.0}


def arena_trainer_outdated():
    """An idle trainer still on older code than tools/ai/pvp_gpu_app.py (it keeps running through a hub restart, so an
    update to it never loaded: user-reported 2026-12-16, Delete said "not found"): stopped, so the next start is new.
    Checked at most once a minute. True when it stopped one."""
    if time.time() - ARENA_TRAINER_CHECK["at"] < 60 or not arena_trainer_up():
        return False
    ARENA_TRAINER_CHECK["at"] = time.time()
    try:
        st = http("GET", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/state", timeout=3, auth=False) or {}
        disk = (AI_DIR / "pvp_gpu_app.py").stat().st_mtime
    except Exception:  # noqa: BLE001
        return False
    if st.get("running") or not st.get("pid") or abs(float(st.get("code") or 0) - disk) < 1:
        return False   # training now, too old to say its process (stop it by hand once), or up to date
    try:
        os.kill(int(st["pid"]), 9)
    except (OSError, ValueError):
        return False
    for _ in range(20):
        if not arena_trainer_up():
            return True
        time.sleep(0.25)
    return True


def arena_train(body):
    """Opens the GPU trainer (tools/ai/pvp_gpu_app.py) in the background; the tab shows its page."""
    arena_trainer_outdated()
    if arena_trainer_up():
        return None
    app = AI_DIR / "pvp_gpu_app.py"
    if not app.exists():
        return "AI training isn't installed on this PC yet."
    py = shutil.which("python") or sys.executable   # the trainer needs PyTorch: the PC's own Python, not the hub's
    # Its Delete asks this hub (the brain comes off the server too; user-asked 2026-12-16: "same tab where the brains
    # are also created"): the hub's port goes along.
    subprocess.Popen([py, str(app), "--no-browser"], cwd=AI_DIR, creationflags=NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "BOTSCAPE_HUB_PORT": str(PORT)})
    for _ in range(40):
        if arena_trainer_up():
            return None
        time.sleep(0.25)
    return "The trainer didn't start (is PyTorch installed?)."


# Players' own fight scripts (user-asked 2026-12-13: "make it easy for people to invent their own hardcoded fighting
# script with .py ... dont include ai training for other players just yet"). A fight script (sdk/arena.py: fight(f) every
# tick) runs here on the player's PC and drives their arena bot through the gateway's /arena/fight; Practice fight puts
# it against the server's basic fighter. The AI training (Train my bot, brains) shows only where tools/ai is: the host.
ARENA_TEMPLATE = ROOT / "scripts" / "templates" / "Arena Fighter.py"
ARENA_FIGHT = {"proc": None, "script": "", "started": 0.0}
ARENA_OPPONENT = {"proc": None, "script": "", "started": 0.0}   # a practice opponent that's one of the player's scripts
ARENA_AUTH = {"token": None}


def arena_training():
    """The AI training is the host's for now: only a PC with tools/ai (never in the players' download) shows it."""
    return (AI_DIR / "pvp_gpu_app.py").exists()


ARENA_SERVER = {"url": None, "at": 0.0}


def _arena_test_server():
    """This PC's own test server (a developer's checkout: .test-server.json), or None."""
    try:
        port = json.loads((ROOT / ".test-server.json").read_text()).get("gateway")
    except (OSError, ValueError):
        return None
    return f"http://127.0.0.1:{port}" if port else None


def arena_gateway():
    """The server fight scripts and practice fights use: the game server's gateway. Before the live server has fight
    scripts, a developer's PC uses its own test server (BOTSCAPE_ARENA_GATEWAY, or .test-server.json's when the live
    gateway's public /arena/season doesn't say fightScripts): user-reported 2026-12-13, "Not found: POST /arena/practice" from a hub
    started without ARENA-HUB-PREVIEW.bat. Asked again every 10 minutes, so it moves to live once live has them."""
    if os.environ.get("BOTSCAPE_ARENA_GATEWAY"):
        return os.environ["BOTSCAPE_ARENA_GATEWAY"].rstrip("/")
    if ARENA_SERVER["url"] and time.time() - ARENA_SERVER["at"] < 600:
        return ARENA_SERVER["url"]
    url, test = gateway_url(), _arena_test_server()
    if test and test != url:
        try:
            status, raw = http_send("GET", url + "/arena/season", None, {}, 5)
            if status >= 400 or not json.loads(raw or b"{}").get("fightScripts"):
                url = test
        except OSError:
            pass
    if url != ARENA_SERVER["url"]:
        ARENA_AUTH["token"] = None   # signed in on the other server
    ARENA_SERVER.update(url=url, at=time.time())
    return url


def arena_token(fresh=False):
    """A player's sign-in on the arena's gateway (the fight script and practice need the character, not an admin key)."""
    if fresh:
        ARENA_AUTH["token"] = None
    if ARENA_AUTH["token"]:
        return ARENA_AUTH["token"]
    if arena_gateway() == gateway_url() and not is_host():
        auth_headers()   # the hub's own sign-in (zazuosu in BotScape.exe, else the saved password)
        if AUTH["token"]:
            ARENA_AUTH["token"] = AUTH["token"]
            return ARENA_AUTH["token"]
    password = os.environ.get("BOTSCAPE_ARENA_PASSWORD") or ""
    if not password and arena_gateway() == _arena_test_server():
        try:   # the test server's own password for the host's character (SPECTATE-TEST.bat shows it too)
            password = (ROOT / "rsmod" / ".data" / "quest-live-password").read_text().strip()
        except OSError:
            pass
    password = password or read_env().get("PASSWORD") or ""
    try:
        status, raw = http_send("POST", arena_gateway() + "/auth", json.dumps({"name": SETTINGS["main"], "password": password}).encode(),
                                {"Content-Type": "application/json"}, 8)
        ARENA_AUTH["token"] = json.loads(raw or b"{}").get("token") if status < 400 else None
    except (OSError, ValueError):
        ARENA_AUTH["token"] = None
    return ARENA_AUTH["token"]


def arena_call(method, path, body=None, timeout=8, _retry=True):
    token = arena_token()
    if not token:
        return {"error": "Couldn't sign in to the arena's server."}
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token, "X-BotScape-Via": "hub"}
    try:
        status, raw = http_send(method, arena_gateway() + path, None if body is None else json.dumps(body).encode(), headers, timeout)
    except OSError as e:
        return {"error": f"The server didn't answer ({e})."}
    if status in (401, 403) and _retry:   # the server restarted and forgot the sign-in ("sign in as this character first")
        arena_token(fresh=True)
        return arena_call(method, path, body, timeout, _retry=False)
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    if status >= 400 and not out.get("error"):
        out["error"] = f"HTTP {status}"
    return out


def arena_fight_scripts():
    """The fight scripts to pick from: the example, then the player's own (.py files in their scripts folder that use
    sdk/arena.py)."""
    out = []
    if ARENA_TEMPLATE.exists():
        out.append({"id": "example", "name": "Arena Fighter", "mine": False, "about": "The basic fighter: copy it to make your own."})
    folder = bot_dir()
    for f in sorted(folder.glob("*.py")) if folder.exists() else []:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "from arena import" in text or "import arena" in text:
            out.append({"id": "mine/" + f.name, "name": f.stem, "mine": True, "file": f.name,
                        "about": "Your own script", "saved": f.stat().st_mtime})
    return out


def arena_script_path(sid):
    if sid == "example":
        return ARENA_TEMPLATE
    if sid.startswith("mine/"):
        name = sid[5:]
        if "/" in name or "\\" in name or name.startswith(".") or not name.endswith(".py"):
            return None
        return bot_dir() / name
    return None


def arena_fight_log(side=1):
    return bot_dir() / ("arena-fight.log" if side == 1 else "arena-fight-opponent.log")


def arena_fight_running(side=1):
    p = (ARENA_FIGHT if side == 1 else ARENA_OPPONENT)["proc"]
    return p is not None and p.poll() is None


def arena_start_script(body=None, side=1):
    """Starts a fight script (stops the one running there): it waits for the bot's fights. side 2: the practice
    opponent's, when it's one of the player's own scripts (their second fighter, BOTSCAPE_ARENA_SIDE=2)."""
    state = ARENA_FIGHT if side == 1 else ARENA_OPPONENT
    sid = (body or {}).get("script") or arena_bot()["script"]
    path = arena_script_path(sid)
    if path is None or not path.exists():
        return "That fight script isn't there any more: pick another."
    if side == 1:
        ARENA_FIGHT["stop_after"] = None   # resumed: a stop waiting for its fight to end is off
    if arena_fight_running(side) and state["script"] == sid:
        return None
    arena_stop_script({}, side)
    arena_call("GET", "/arena/season")   # signs in again first when the server forgot the hub's sign-in (a restart)
    arena_call("GET", "/arena/fight")
    token = arena_token()
    if not token:
        return "Couldn't sign in to the arena's server."
    python = sys.executable.replace("pythonw.exe", "python.exe")
    env = dict(os.environ, BOT_GATEWAY=arena_gateway(), BOT_TOKEN=token, BOT_MAIN=SETTINGS["main"].lower(),
               PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", BOTSCAPE_ARENA_SIDE=str(side))
    bot_dir().mkdir(parents=True, exist_ok=True)
    log = open(arena_fight_log(side), "w", encoding="utf-8")
    state.update(proc=subprocess.Popen([python, "-u", str(path), SETTINGS["main"].lower()], cwd=path.parent, env=env,
                                       stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW),
                 script=sid, started=time.time())
    return None


def arena_stop_script(body, side=None):
    for s in ((1, 2) if side is None else (side,)):
        state = ARENA_FIGHT if s == 1 else ARENA_OPPONENT
        p = state["proc"]
        if p is not None and p.poll() is None:
            p.terminate()
        state.update(proc=None)
    return None


def arena_wait_ready(side):
    """The script signs in and asks for its fight once a second: give it that long before the server looks for it."""
    for _ in range(20):
        if not arena_fight_running(side):
            return "The fight script stopped: " + (arena_log_tail(1, side) or ["no output"])[-1]
        if "waiting for a fight" in "\n".join(arena_log_tail(5, side)):
            return None
        time.sleep(0.25)
    return None


def arena_script_name(sid):
    """A fight script's name as the bot's name in game (user-asked 2026-12-13: "script name is the bots name"): its
    file's name, 12 letters at most; the example's bots are Arena Bot."""
    if str(sid).startswith("ai/"):   # an AI bot: its brain's name
        parts = arena_brain_parts(str(sid)[3:])
        return (parts[2] if parts and parts[2] else "AI Bot")[:12]
    if sid == "example" or not str(sid).startswith("mine/"):
        return "Arena Bot"
    return " ".join(re.sub(r"[^A-Za-z0-9 _-]", "", Path(sid[5:]).stem).split())[:12].strip() or "Arena Bot"


def arena_rename_entry(old, new):
    """The bot's ladder entry renamed on the arena's server first (user-asked 2026-12-20: "rename my bots ... both
    hardcoded and AI ones"): its MMR, record and matches move to the new name. An error stops the rename here too, so
    the PC and the ladder never disagree."""
    if arena_slug(old) == arena_slug(new):
        return None
    r = arena_call("POST", "/arena/bot/rename", {"from": arena_entry(old), "name": new}, timeout=8)
    return f"Not renamed: {r['error']}" if r.get("error") else None


def arena_rename(body):
    """Right-click > Rename in My bots: a fight script's file, or a brain's folder (its name: the bot's name in game)."""
    new = " ".join(str(body.get("name") or "").split())
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", new):
        return "A name is 1 to 12 letters, numbers, spaces, - or _ (it's the bot's name in the game)."
    bot = dict(SETTINGS.get("arena_bot") or {})
    if body.get("kind") == "brain":
        parts = arena_brain_parts(body.get("id"))
        if parts is None:
            return "That brain isn't on this PC."
        folder, loadout, _, model = parts
        target = folder.parent / f"pvp_{loadout}~{new}"
        if target.exists():
            return f"There's already a brain called {new}."
        if arena_trainer_up():
            try:
                st = http("GET", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/state", timeout=3, auth=False) or {}
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("running"):
                return "Stop the training first: it's saving brains right now."
        err = arena_rename_entry(folder.name.split("~", 1)[-1], new)
        if err:
            return err
        folder.rename(target)
        if str(bot.get("brain", "")).startswith(folder.name + ":"):
            bot["brain"] = f"{target.name}:{bot['brain'].split(':', 1)[1]}"
        if str(bot.get("script", "")).startswith(f"ai/{folder.name}:"):   # the bot is this AI bot
            bot["script"] = f"ai/{target.name}:{bot['script'].split(':', 1)[1]}"
    else:
        sid = str(body.get("id") or "")
        path = arena_script_path(sid)
        if not sid.startswith("mine/") or path is None or not path.exists():
            return "Only your own bots can be renamed: make one with + New bot (it starts from the example)."
        target = path.with_name(new + ".py")
        if target.exists() and target.resolve() != path.resolve():
            return f"There's already a script called {new}."
        err = arena_rename_entry(path.stem, new)
        if err:
            return err
        path.rename(target)
        for k in ("script", "opponent"):
            if bot.get(k) == sid:
                bot[k] = "mine/" + target.name
        if ARENA_FIGHT.get("script") == sid:
            ARENA_FIGHT["script"] = "mine/" + target.name
    SETTINGS["arena_bot"] = bot
    save_settings(SETTINGS)
    return None


def arena_delete(body):
    """Right-click > Delete in My bots (user-asked 2026-12-13: "can I also delete my bots?"): one of the player's fight
    scripts, or a brain. Never gone for good: moved into a .deleted folder beside it (bots/<main>/.deleted,
    tools/ai/models/.deleted), so a misclick can be undone by moving it back."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bot = dict(SETTINGS.get("arena_bot") or {})
    if body.get("kind") == "brain":
        parts = arena_brain_parts(body.get("id"))
        if parts is None:
            return "That brain isn't on this PC."
        folder = parts[0]
        if arena_trainer_up():
            try:
                st = http("GET", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/state", timeout=3, auth=False) or {}
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("running"):
                return "Stop the training first: it's saving brains right now."
        # Off the server too (user-asked 2026-12-16: "delete brains"): a deleted bot kept its uploaded brain and played
        # ranked on. Its ladder record (rating, matches) stays.
        if parts[2]:
            gone = arena_call("POST", "/arena/brain/delete", {"bot": parts[2]}, timeout=10)
            if gone.get("error") and "didn't answer" not in gone["error"]:
                return f"The server didn't let go of it: {gone['error']}"
        trash = folder.parent / ".deleted"
        trash.mkdir(exist_ok=True)
        folder.rename(trash / f"{folder.name} {stamp}")
        if str(bot.get("brain", "")).startswith(folder.name + ":"):
            bot["brain"] = ""
        if str(bot.get("script", "")).startswith(f"ai/{folder.name}:"):
            bot["script"] = "example"
    else:
        sid = str(body.get("id") or "")
        path = arena_script_path(sid)
        if not sid.startswith("mine/") or path is None or not path.exists():
            return "Only your own bots can be deleted (the example stays)."
        for side, state in ((1, ARENA_FIGHT), (2, ARENA_OPPONENT)):
            if state.get("script") == sid:
                arena_stop_script({}, side)
        trash = path.parent / ".deleted"
        trash.mkdir(exist_ok=True)
        path.rename(trash / f"{path.stem} {stamp}.py")
        if bot.get("script") == sid:
            bot["script"] = "example"
        if bot.get("opponent") == sid:
            bot["opponent"] = "basic"
    SETTINGS["arena_bot"] = bot
    save_settings(SETTINGS)
    return None


def arena_zip_steps(path):
    """A brain save's training steps (its .zip's "data"), or None."""
    import zipfile
    try:
        return int(json.loads(zipfile.ZipFile(path).read("data")).get("num_timesteps", 0))
    except Exception:  # noqa: BLE001 - missing, or being written
        return None


def arena_versions(folder):
    """The bot's version list (newest first): each upload and each version tested against the live one."""
    try:
        return json.loads((folder / "arena_versions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def arena_note_version(folder, row):
    rows = [{"at": time.time(), **row}] + arena_versions(folder)
    (folder / "arena_versions.json").write_text(json.dumps(rows[:40]), encoding="utf-8")


def arena_upload_brain(bid, why="picked", score=None, vs=None, bot=None):
    """An AI bot's brain to the arena's server (its plain-numbers file, export_brain.py; never the trainer's .zip): the
    server fights with it. An error, or None."""
    parts = arena_brain_parts(bid)
    if parts is None:
        return "That AI bot isn't on this PC."
    folder, loadout, name, model = parts
    out = folder / "brain.json"
    py = shutil.which("python") or sys.executable
    r = subprocess.run([py, str(AI_DIR / "export_brain.py"), "--loadout", loadout, "--brain", name, "--model", model,
                        "--out", str(out)], cwd=AI_DIR, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=180)
    if r.returncode != 0 or not out.exists():
        return "Couldn't export the AI bot: " + ((r.stdout + r.stderr).strip().splitlines() or ["no output"])[-1]
    # bot: its own ladder entry (user-asked 2026-12-15: each bot its own MMR); none: the account's own (practice).
    path = "/arena/brain" + (f"?bot={urllib.parse.quote(bot)}" if bot else "")
    up = arena_call("POST", path, json.loads(out.read_text()), timeout=60)
    if not up.get("error"):
        # The live version's copy (the next one is tested against it) and its line in the version list.
        src = folder / f"{model}.zip"
        if not src.exists():
            src = folder / "pool" / f"{model}.zip"
        try:
            if src.resolve() != (folder / "pvp_arena_live.zip").resolve():
                shutil.copy(src, folder / "pvp_arena_live.zip")
            arena_note_version(folder, {"steps": arena_zip_steps(folder / "pvp_arena_live.zip"), "live": True,
                                        "score": score, "vs": vs, "why": why})
        except OSError:
            pass
    return up.get("error")


def arena_new_ai(body):
    """+ New AI bot (user-asked 2026-12-13): a new named brain trained in the background on the GPU trainer
    (tools/ai/pvp_gpu_app.py) for the length picked; it shows in My bot's list once it's first saved (2 minutes)."""
    name = " ".join(str(body.get("name") or "").split())
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", name):
        return "A name is 1 to 12 letters, numbers, spaces, - or _ (it's the bot's name in the game)."
    loadout = arena_bot()["loadout"]
    if (AI_DIR / "models" / f"pvp_{loadout}~{name}").exists():
        return f"There's already an AI bot called {name}."
    err = arena_train({})
    if err:
        return err
    steps = max(10, min(20000, int(body.get("steps") or 500)))
    r = http("POST", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/start", {"loadout": loadout, "envs": 16384, "steps": steps,
                                                                     "new": False, "brain": name, "device": body.get("device")},
             timeout=10, auth=False) or {}
    if not r.get("ok"):
        return r.get("message") or "The trainer didn't start."
    return None


def arena_ai_training():
    """The GPU trainer's training now (for My bot's progress card), or None."""
    if not arena_training() or not arena_trainer_up():
        return None
    try:
        st = http("GET", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/state", timeout=3, auth=False) or {}
    except Exception:  # noqa: BLE001
        return None
    if not st.get("running") or st.get("kind") != "train":
        return None
    s, last = st.get("settings") or {}, st.get("last") or {}
    return {"brain": s.get("brain") or "", "loadout": s.get("loadout"), "target": int(float(s.get("steps") or 0) * 1_000_000),
            "steps": last.get("steps"), "score": last.get("score"), "started": st.get("started"),
            "sps": last.get("sps")}


AI_DEVICES = []


def arena_ai_devices():
    """The graphics cards and the CPU a new AI bot can train on (the trainer's list, kept once it's been seen)."""
    if not AI_DEVICES and arena_training() and arena_trainer_up():
        try:
            AI_DEVICES.extend((http("GET", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/state", timeout=3, auth=False) or {})
                              .get("devices") or [])
        except Exception:  # noqa: BLE001
            pass
    return AI_DEVICES


def arena_ai_stop(body):
    try:
        http("POST", f"http://127.0.0.1:{ARENA_TRAINER_PORT}/stop", {}, timeout=5, auth=False)
    except Exception:  # noqa: BLE001
        return "The trainer didn't answer."
    return None


def arena_practice(body):
    """A practice fight, unrated: the bot's fight script against the opponent picked in My bots: the server's Basic
    Fighter, itself (a second copy of its script) or another of the player's scripts. Their character watches it."""
    bot = arena_bot()
    opponent = bot["opponent"]
    ai = bot["script"].startswith("ai/")
    if ai:
        err = arena_upload_brain(bot["script"][3:])
        arena_stop_script({}, 1)   # the server fights the AI bot: no script of ours on side 1
    else:
        err = arena_start_script({}) or arena_wait_ready(1)
    if err:
        return err
    if opponent == "me":
        return arena_practice_yourself(bot, ai)
    own = opponent != "basic"
    if own:
        err = arena_start_script({"script": opponent}, side=2) or arena_wait_ready(2)
        if err:
            return "The opponent's script: " + err
    else:
        arena_stop_script({}, 2)
    # The names above the bots in the fight: their scripts' names (the same twice: the server adds a 2).
    r = arena_call("POST", "/arena/practice", {"name": arena_script_name(bot["script"]), "opponent": "script" if own else "basic",
                                               "name2": arena_script_name(opponent) if own else "", "brain": ai})
    if r.get("error"):
        return r["error"]
    # Watched as your watch character (arena_spectate), never your own: the client opens and it's taken in.
    w = arena_spectate({})
    if isinstance(w, str):
        return w
    ARENA_FIGHT["message"] = r.get("message", "") + ((" " + w["message"]) if w.get("message") else "")
    return None


def arena_practice_yourself(bot, ai):
    """You against your bot (user-asked 2026-12-14: "option to try to fight it itself"), unrated: the game opens as your
    sparring character, a separate account the server made for these fights (never your own or anyone's: "I dont want
    it to mess up any characters in main game"). The server sets it up with the fight's kit; you do the fighting."""
    arena_stop_script({}, 2)   # no second script: you are the opponent
    r = arena_call("POST", "/arena/practice", {"name": arena_script_name(bot["script"]), "opponent": "me", "brain": ai})
    if r.get("error"):
        return r["error"]
    login, password = r.get("login") or "", r.get("password") or ""
    if not login or not password:
        return "The server didn't say which character to fight as."
    ARENA_FIGHT["message"] = (r.get("message", "") + f" The game opens as your sparring character {login}:"
                              " the fight starts once it's in. It has its own items and levels, not your character's.")
    arena_open_client(login, password, wait=5 if r.get("new") else 0)
    return None


def _listening(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


# The spectator client (user-asked 2026-12-20: "spectator client just like opens quickly ... so we can like open it
# instantly"): the watch character's client runs with its own RuneLite home (.botscape-spectator: its own settings, a
# copy of the game cache the first time), started by the hub, never through Open-RuneLite.bat. The player's own client
# (.botscape-client, Open-RuneLite.bat, the plugin) is untouched by it (user-asked: "make sure this doesnt break the
# actual game client"). Opened ahead of time, minimized, when the Bot Arena is opened: Watch then only moves the watch
# character into the fight and brings the window up.
SPECTATOR_HOME = ROOT / ".botscape-spectator"
SPECTATOR_WARM = {"at": 0.0, "busy": False}


def _spectator_ps_filter():
    home = str(SPECTATOR_HOME).replace("'", "''")
    return ("Get-CimInstance Win32_Process -Filter \"Name='javaw.exe' or Name='java.exe'\" | "
            "? { $_.CommandLine -like '*user.home=" + home + " *' -or $_.CommandLine -like '*user.home=" + home + "\"*' }")


def arena_spectator_running():
    """A spectator client (its own RuneLite home) is open."""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-c", "if (" + _spectator_ps_filter() + ") { 'yes' }"],
                             capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout
        return "yes" in out
    except (OSError, subprocess.SubprocessError):
        return False


# The plugins the spectator keeps on (user-asked 2026-12-20: "is there way to not load the runelite plugins?"): Bot
# Scape's own, the GPU's (its smooth view) and the settings panel. Every other built-in one is off in its own profile.
SPECTATOR_PLUGINS_ON = {"botscapeplugin", "gpuplugin", "configplugin"}


def arena_spectator_slim():
    """Turns off every RuneLite built-in plugin but SPECTATOR_PLUGINS_ON in the spectator's own profiles (its home's
    profiles2, never the player's .botscape-client): RuneLite still lists them at start but starts none, so it opens
    sooner and waits on less memory. Before each start (the client rewrites the file while it runs)."""
    import zipfile
    names = set()
    for jar in (ROOT / "tools" / "runelite" / "lib").glob("*.jar"):
        try:
            with zipfile.ZipFile(jar) as z:
                names |= {n.rsplit("/", 1)[1][:-6].lower() for n in z.namelist()
                          if n.startswith("net/runelite/client/plugins/") and n.endswith("Plugin.class") and "$" not in n}
        except (OSError, zipfile.BadZipFile):
            continue
    for prof in (SPECTATOR_HOME / ".runelite" / "profiles2").glob("*.properties"):
        if prof.name.startswith("$"):
            continue
        try:
            lines = prof.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        keep = [ln for ln in lines if not (ln.startswith("runelite.") and ln.split("=", 1)[0][9:] in names)]
        keep += [f"runelite.{n}={'true' if n in SPECTATOR_PLUGINS_ON else 'false'}" for n in sorted(names)]
        try:
            prof.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except OSError:
            pass


def arena_spectator_close():
    """Closes a spectator client open from an earlier watch (its own RuneLite home: never the player's own client)."""
    try:
        subprocess.run(["powershell", "-NoProfile", "-c", _spectator_ps_filter() + " | % { Stop-Process -Id $_.ProcessId -Force }"],
                       capture_output=True, timeout=20, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def arena_spectator_launch(login, host, password, minimized=False):
    """Starts the spectator client as [login] on [host] (it logs itself in: BotScapePlugin's own login with the
    password given). False when RuneLite isn't fetched yet (the caller opens it the usual way then)."""
    lib = ROOT / "tools" / "runelite" / "lib"
    if not (lib / "botscape-injected-anyhost-client.jar").exists():
        return False
    # One spectator at a time: one open for an earlier watch (another shared watcher, ArenaWatchers) closes first.
    arena_spectator_close()
    # Its own home; the game cache and the RuneLite settings copied from the player's client once (no 190 MB download).
    own, mine = SPECTATOR_HOME / ".runelite", ROOT / ".botscape-client" / ".runelite"
    for part in ("jagexcache", "profiles2"):
        if not (own / part).exists() and (mine / part).exists():
            try:
                shutil.copytree(mine / part, own / part)
            except OSError:
                pass
    arena_spectator_slim()
    java = ROOT / "runtime" / "jre" / "bin" / "javaw.exe"
    java = str(java) if java.exists() else (shutil.which("javaw") or "javaw")
    args = [java, "-XX:+DisableAttachMechanism", "-Xmx768m", "-Xss2m", "-XX:CompileThreshold=1500",
            f"-Duser.home={SPECTATOR_HOME}", f"-Dbotscape.root={ROOT}{os.sep}.", f"-Dbotscape.main={SETTINGS['main']}",
            f"-Dbotscape.login={login}", f"-Dbotscape.gateway=http://{host}:7780",
            "-cp", str(lib / "*"), "net.runelite.client.RuneLite", f"--jav_config=http://{host}:8080/jav_config.ws"]
    SPECTATOR_HOME.mkdir(exist_ok=True)
    subprocess.Popen(args, cwd=ROOT, env=dict(os.environ, BOTSCAPE_CLIENT_PASSWORD=password or ""))
    if minimized:
        threading.Thread(target=arena_spectator_minimize, daemon=True).start()
    return True


def arena_spectator_minimize():
    """Keeps the just-started spectator client minimized (no focus taken) while it starts and logs in: its windows
    (the splash, then the client) are minimized as they appear, for 90 s. Watch brings it up (focus_client)."""
    script = (
        "Add-Type -Name W -Namespace S -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool ShowWindow(System.IntPtr h, int c);"
        "[DllImport(\"user32.dll\")] public static extern bool IsIconic(System.IntPtr h);';"
        "$end = (Get-Date).AddSeconds(90); while ((Get-Date) -lt $end) { "
        + _spectator_ps_filter() + " | % { $h = (Get-Process -Id $_.ProcessId).MainWindowHandle;"
        " if ($h -ne 0 -and -not [S.W]::IsIconic($h)) { [S.W]::ShowWindow($h, 7) | Out-Null } }; Start-Sleep -Milliseconds 400 }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-c", script], timeout=100, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def arena_spectator_warm(body=None):
    """The Bot Arena was opened: the spectator client started now, minimized and logged in, so Watch is instant. Not
    when one is open already, the player hasn't turned it on (settings "arena_spectator_ready": true), or it was tried in
    the last 5 minutes. In the background; never an error on the page."""
    # Off unless asked for (user-asked 2026-12-20: "what is that spectator client that keeps opening"): settings
    # "arena_spectator_ready": true opens it ahead; otherwise Watch opens it (about 7 s, its plugins off).
    f = fast_client()
    if f and f.find(ROOT, f.WATCH):   # it opens in seconds: nothing to start ahead
        return None
    if SETTINGS.get("arena_spectator_ready") is not True or SPECTATOR_WARM["busy"] or time.time() - SPECTATOR_WARM["at"] < 300:
        return None
    SPECTATOR_WARM.update(at=time.time(), busy=True)

    def run():
        try:
            if arena_spectator_running():
                return
            r = arena_call("POST", "/arena/watch", {"spectator": True, "ready": True}, timeout=30)
            if r.get("error") or not r.get("login") or not r.get("password"):
                return
            arena_open_client(r["login"], r["password"], wait=5 if r.get("new") else 0, minimized=True)
        except Exception:  # noqa: BLE001 - a warm-up that fails leaves Watch as it was
            pass
        finally:
            SPECTATOR_WARM["busy"] = False
    threading.Thread(target=run, daemon=True).start()
    return None


def arena_open_client(login=None, password=None, wait=0, minimized=False, watch=False):
    """The client for an arena fight: your main to watch it, or [login] with [password] (your sparring character, to
    fight it yourself; [wait] seconds first after the server just made it, so its first save is done). [watch]: [login]
    is the watch character."""
    if wait:
        time.sleep(wait)
    if login and not minimized and arena_gateway() != _arena_test_server() and arena_open_fast(login, password, watch):
        return None
    # A changed plugin is made first, as Open client does (user-reported 2026-12-15: the arena's client kept the old
    # one: this path ran Open-RuneLite.bat without it). If a client has it open it can't go in: opened anyway.
    prepare_client()
    test = arena_gateway() == _arena_test_server()
    if login:
        if focus_client(login, "127.0.0.1" if test else server_host()):
            return None
    elif not test:
        return open_client(SETTINGS["main"])
    # A developer's test server (the live one has no fight scripts yet): the client on 127.0.0.1 reaches it through
    # SPECTATE-TEST.bat's two helpers (the ports forwarded, the client's config page), started here when they aren't
    # running, and logs in with the test server's own password (BOTSCAPE_CLIENT_PASSWORD: bot.env keeps the live one).
    if not login and focus_client(SETTINGS["main"], "127.0.0.1"):
        return None
    if login and not test:
        if arena_spectator_launch(login, server_host(), password, minimized):
            return None
        subprocess.Popen(["cmd", "/c", str(ROOT / CLIENT_BAT), SETTINGS["main"], login, server_host()], cwd=ROOT,
                         creationflags=NO_WINDOW, env=dict(os.environ, BOTSCAPE_CLIENT_PASSWORD=password))
        return None
    py = shutil.which("python") or sys.executable
    osrs = ROOT.parent / "OSRS"
    # Both forwarded ports: the game (43594) and the gateway (7780) the plugin asks (its hider, the bot's view). A
    # forwarder holding only one of them (two were started; the one stopped had the gateway) left the plugin blind.
    if not (_listening(43594) and _listening(7780)):
        subprocess.run(["powershell", "-NoProfile", "-c", "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                        "? { $_.CommandLine -like '*forward_ports.py*' } | % { Stop-Process -Id $_.ProcessId -Force }"],
                       creationflags=NO_WINDOW, timeout=20)
        subprocess.Popen([py, str(ROOT / "tools" / "archive" / "forward_ports.py")], cwd=ROOT, creationflags=NO_WINDOW)
    if not _listening(8080) and (osrs / "launcher" / "config_server.py").exists():
        subprocess.Popen([py, str(osrs / "launcher" / "config_server.py")], cwd=osrs, creationflags=NO_WINDOW,
                         env=dict(os.environ, BOTSCAPE_GATEWAY=arena_gateway(), INVOCATION_ID="spectate"))
    if not login:
        try:
            password = (ROOT / "rsmod" / ".data" / "quest-live-password").read_text().strip()
        except OSError:
            password = ""
    if login and arena_spectator_launch(login, "127.0.0.1", password, minimized):
        return None
    subprocess.Popen(["cmd", "/c", str(ROOT / CLIENT_BAT), SETTINGS["main"], login or SETTINGS["main"], "127.0.0.1"], cwd=ROOT,
                     creationflags=NO_WINDOW, env=dict(os.environ, BOTSCAPE_CLIENT_PASSWORD=password))
    return None


def arena_log_tail(n=8, side=1):
    try:
        lines = arena_fight_log(side).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()][-n:]


def arena_bot_count():
    """Your bots: your own fight scripts and your AI bots of this season."""
    return sum(1 for x in arena_fight_scripts() if x.get("mine")) + len(arena_my_ai_bots())


def arena_copy_example(body):
    """A new bot (My bot's + New bot, user-asked 2026-12-13: "where I can create new... as someone who doesnt wanna make
    ai bot"): the example fighter copied into the player's scripts folder under the name given (the bot's name in the
    game), or My Fighter, My Fighter 2..., and picked. Not past ARENA_MAX_BOTS bots (your scripts and AI bots together:
    the ladder plays at most that many of yours, user-asked 2026-12-20: "make it clear that u can like make only 5")."""
    have = arena_bot_count()
    if have >= ARENA_MAX_BOTS:
        return f"You have {have} bots, the most you can have: delete one (right-click it) to make another."
    folder = bot_dir()
    folder.mkdir(parents=True, exist_ok=True)
    wanted = " ".join(str((body or {}).get("name") or "").split())
    if wanted:
        if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", wanted):
            return "A name is 1 to 12 letters, numbers, spaces, - or _ (it's the bot's name in the game)."
        if (folder / f"{wanted}.py").exists():
            return f"There's already a bot called {wanted}."
        name = f"{wanted}.py"
    else:
        n, name = 1, "My Fighter.py"
        while (folder / name).exists():
            n += 1
            name = f"My Fighter {n}.py"
    text = ARENA_TEMPLATE.read_text(encoding="utf-8").replace('"""Arena Fighter: a basic fighting script',
                                                               f'"""{name[:-3]}: my fighting script (from Arena Fighter,', 1)
    (folder / name).write_text(text, encoding="utf-8")
    return arena_set_bot({"script": "mine/" + name})


def arena_edit(body):
    """Opens the bot's fight script in an editor (VS Code, Cursor, PyCharm, Notepad++...). The example is copied first
    (My Fighter.py): the hub's updates replace the example, never the player's own copy. VS Code and the like get the
    SDK on their Python path, so f. lists everything a fight has (sdk/arena.py)."""
    editor = next((e for e in EDITORS if e["id"] == (body.get("editor") or SETTINGS.get("editor"))), None) or (EDITORS[0] if EDITORS else None)
    if editor is None:
        return "No editor found on this PC."
    # Right-click > Open (user-asked 2026-12-20: "right click my hardcoded scripts too ... and open them"): that script;
    # the example opens as it is, to read (the hub's updates replace it: + New bot makes your own copy).
    asked = str(body.get("script") or "")
    if asked == "example":
        return open_path_in_editor(ARENA_TEMPLATE, editor["id"])
    if asked.startswith("mine/"):
        sid = asked
    else:
        if not arena_bot()["script"].startswith("mine/"):
            err = arena_copy_example({})
            if err:
                return err
        sid = arena_bot()["script"]
    if editor["id"] in ("vscode", "cursor", "windsurf"):
        conf = bot_dir() / ".vscode" / "settings.json"
        try:
            data = json.loads(conf.read_text(encoding="utf-8")) if conf.exists() else {}
            paths = data.setdefault("python.analysis.extraPaths", [])
            if str(ROOT / "sdk") not in paths:
                paths.append(str(ROOT / "sdk"))
                conf.parent.mkdir(parents=True, exist_ok=True)
                conf.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except (OSError, ValueError):
            pass   # a settings file we can't read: the editor still opens, without the SDK's hints
    return open_in_editor({"script": sid, "editor": editor["id"]})


# A player fighting a bot in the game client (Challenge it yourself, or practising against your own bot): not
# watchable, but the bot's leaderboard row shows it (user-asked 2026-12-20: "if u are challenging the bot urself show
# it similiarly like u do with the spectator"). The bot's ladder entry, its name, the player and both hitpoints.
ARENA_PLAYER_FIGHTS = {"list": []}


def arena_player_fights(live):
    return [{"id": m.get("id"), "key": str(m.get("a") or ""), "bot": m.get("aName") or m.get("a"),
             "player": str(m.get("b", "")).removesuffix("#you").split("~")[0], "hp": m.get("hp") or [None, None],
             "ticks": m.get("ticks"), "phase": m.get("phase")}
            for m in live if str(m.get("b", "")).endswith("#you")]


def arena_live_fights():
    """The fights running now on the arena's server (user-asked 2026-12-13: "some UI where I can click to go see active
    fights if multiple are happening"): id, the bots' names as shown, practice or ranked, HP, tick."""
    r = arena_call("GET", "/arena/matches", timeout=4)
    ARENA_PLAYER_FIGHTS["list"] = arena_player_fights(r.get("live") or [])
    return [{"id": m.get("id"), "a": m.get("aName") or m.get("a"), "b": m.get("bName") or m.get("b"),
             "a_account": m.get("a"), "b_account": m.get("b"), "records": m.get("records"),
             "rated": bool(m.get("rated")), "tourney": m.get("tourney"), "phase": m.get("phase"), "hp": m.get("hp") or [None, None],
             "ticks": m.get("ticks"), "watchers": m.get("watchers", 0), "watcherNames": m.get("watcherNames") or [],
             "mine": SETTINGS["main"].lower() in (str(m.get("aOwner") or m.get("a", "")).lower().split("~")[0].removesuffix("#2"),
                                                  str(m.get("bOwner") or m.get("b", "")).lower().split("~")[0].removesuffix("#2")),
             # Which side is yours (user-asked 2026-12-20: your bot's name marked in Fights now, not a "Yours" tag).
             "mineSides": [SETTINGS["main"].lower() == str(m.get(k + "Owner") or m.get(k, "")).lower().split("~")[0].removesuffix("#2")
                           for k in ("a", "b")]}
            for m in (r.get("live") or []) if not str(m.get("b", "")).endswith("#you")]   # sparring fights can't be watched


def arena_spectate(payload):
    """Watch as your watch character (user-asked 2026-12-20: "we dont interfere with our main botscape accounts ... spectate
    them ... from their acc"): the server readies your sparring character (a separate account it made, hidden, that can't
    trade or keep anything) with a new password and takes it in; the client opens logged in as it. Your own character
    is never moved. The server's answer, or an error."""
    r = arena_call("POST", "/arena/watch", dict(payload, spectator=True), timeout=30)
    if r.get("error"):
        return r["error"]
    login, password = r.get("login") or "", r.get("password") or ""
    if not login or not password:
        return "The server didn't say which character to watch as."
    arena_open_client(login, password, wait=5 if r.get("new") else 0, watch=True)
    return r


def arena_challenge(body):
    """Challenge a ladder bot yourself (user-asked 2026-12-20): the server lends you a fighter (no account of your own)
    and starts an unrated fight against the bot's brain; the client opens logged in as that fighter."""
    bot = str(body.get("bot") or "")
    if not bot:
        return "Which bot?"
    r = arena_call("POST", "/arena/challenge", {"bot": bot}, timeout=40)
    if r.get("error"):
        return r["error"]
    if not r.get("login") or not r.get("password"):
        return "The server didn't say which fighter to log in as."
    arena_open_client(r["login"], r["password"], wait=5 if r.get("new") else 0)
    ARENA_FIGHT["message"] = r.get("message", "")
    return None


def arena_watch_match(body):
    """Watch one of the running fights in the game, as your watch character (arena_spectate): the client opens as it."""
    # "bot": watch that bot (user-asked 2026-12-16): its match now, or wait for its next one, and on to each after.
    r = arena_spectate({"match": body.get("match"), "side": body.get("side") or None, "bot": body.get("bot") or None})
    if isinstance(r, str):
        return r
    ARENA_FIGHT["message"] = r.get("message", "")
    return None


def arena_fight_state_restart():
    """A fight script the server signed out (a server restart: sdk/arena.py ends with code 3): started again, signed in."""
    for side, state in ((1, ARENA_FIGHT), (2, ARENA_OPPONENT)):
        p = state["proc"]
        if p is not None and p.poll() == 3 and state.get("script"):
            arena_token(fresh=True)
            arena_start_script({"script": state["script"]}, side)


def arena_fight_state():
    arena_fight_state_restart()
    return {"running": arena_fight_running(), "script": ARENA_FIGHT["script"], "log": arena_log_tail(),
            "opponentRunning": arena_fight_running(2), "opponentScript": ARENA_OPPONENT["script"], "opponentLog": arena_log_tail(4, 2),
            "message": ARENA_FIGHT.get("message", ""), "server": arena_gateway()}


# --- web server ----------------------------------------------------------------------------------

# Only the hub's own page may use this server (security scan 2026-12-29). Any website open in the player's browser can send
# requests to 127.0.0.1 too, and nothing checked who asked: one could sign the hub in to another account, wait for that
# account's scripts to sync and run one on the player's PC. Now every request must name this address (Host: a website
# can point its own domain at 127.0.0.1), and every POST must come from this page (Origin) with the token made at each
# start, which only this page has.
HUB_TOKEN = secrets.token_urlsafe(32)
# Put in the page's head: adds the token to the page's own POSTs. After a hub restart an open page has the old token: it
# reads the new one from the hub and sends the request once more, so nothing typed is lost.
HUB_TOKEN_SCRIPT = """<script>(() => {
  let token = "%s";
  const plain = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    const method = ((init && init.method) || (input instanceof Request ? input.method : "GET")).toUpperCase();
    if (method !== "POST" || url.origin !== location.origin) return plain(input, init);
    const send = () => {
      const headers = new Headers((init && init.headers) || (input instanceof Request ? input.headers : undefined));
      headers.set("X-Hub-Token", token);
      return plain(input instanceof Request ? input.clone() : input, { ...init, headers });
    };
    const res = await send();
    if (res.status !== 403 || res.headers.get("X-Hub-Stale") !== "1") return res;
    const fresh = /let token = "([\\w-]+)"/.exec(await (await plain("/", { cache: "no-store" })).text());
    if (!fresh || fresh[1] === token) return res;
    token = fresh[1];
    return send();
  };
})();</script>""" % HUB_TOKEN


def hub_page(html):
    return html.replace(b"<head>", b"<head>\n" + HUB_TOKEN_SCRIPT.encode(), 1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def own_address(self):
        """The request names this hub's own address, not a website's domain pointed at this PC."""
        return self.headers.get("Host", "").lower() in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def refuse(self, error, stale=False):
        # Its body is read first (a little of it): closing with it unread can drop the answer on Windows.
        try:
            self.rfile.read(min(max(int(self.headers.get("Content-Length") or 0), 0), 1_000_000))
        except (OSError, ValueError):
            pass
        data = json.dumps({"ok": False, "error": error}).encode()
        self.send_response(403)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if stale:
            self.send_header("X-Hub-Stale", "1")
        self.end_headers()
        self.wfile.write(data)

    def send(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if not EMBEDDED:   # no website shows the hub in a frame of its own (the Zazuosu launcher may)
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.own_address():
            return self.refuse("Open the hub from Bot Scape.")
        url = urllib.parse.urlparse(self.path)
        if url.path == "/api/overview":
            return self.send(200, WORLD.get())
        if url.path.startswith("/api/wiki-icon/") and url.path.endswith(".png"):
            body = wiki_icon(url.path[len("/api/wiki-icon/"):-4])
            if body is None:
                return self.send(404, {"error": "not found"})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=604800")
            self.end_headers()
            self.wfile.write(body)
            return None
        if url.path == "/api/clog-categories":
            # The collection log's entries (the website serves them from the game server's data), kept 6 hours.
            if not CLOG_CATEGORIES["body"] or time.time() - CLOG_CATEGORIES["at"] > 6 * 3600:
                try:
                    req = urllib.request.Request(f"{ZAZUOSU_WEB}/osrs/api/clog-categories", headers={"User-Agent": "BotScape hub"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        CLOG_CATEGORIES.update(body=r.read(), at=time.time())
                except (OSError, ValueError):
                    CLOG_CATEGORIES["at"] = time.time() - 6 * 3600 + 120   # unreachable: asked again in 2 minutes
            body = CLOG_CATEGORIES["body"] or b"[]"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return None
        if url.path.startswith("/api/item-icon/") and url.path.endswith(".png"):
            try:
                item = int(url.path[len("/api/item-icon/"):-4])
                n = int(urllib.parse.parse_qs(url.query).get("n", ["1"])[0])
            except ValueError:
                return self.send(404, {"error": "not found"})
            body = item_icon(item, n)
            if body is None:
                return self.send(404, {"error": "not found"})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=604800")
            self.end_headers()
            self.wfile.write(body)
            return None
        if url.path == "/api/winter":
            # The monitor's Winter look, from the website (auto / on / off), kept a minute.
            if time.time() - WINTER["at"] > 60:
                st = http("GET", "https://zazuosu.com/osrs/api/winter", timeout=6, auth=False) or {}
                WINTER.update(at=time.time(), mode=st.get("mode") if st.get("mode") in ("auto", "on", "off") else WINTER["mode"])
            return self.send(200, {"mode": WINTER["mode"]})
        if url.path == "/api/cursors/stream":
            # The other cursors on this page, from the website's event stream, passed on as it comes.
            if not zazuosu_token():
                return self.send(401, {"error": "sign in"})
            req = urllib.request.Request("https://zazuosu.com/osrs/api/cursors/stream?" + (url.query or ""),
                                         headers={"X-BS-Token": zazuosu_token(), "User-Agent": "BotScape-hub"})
            try:
                with urllib.request.urlopen(req, timeout=70) as r:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    while True:
                        line = r.readline()
                        if not line:
                            break
                        self.wfile.write(line)
                        if line in (b"\n", b"\r\n"):
                            self.wfile.flush()
            except Exception:  # noqa: BLE001 - offline, or the page closed the stream
                pass
            return None
        if url.path == "/api/hats":   # the Christmas hats on profile pictures, from the website
            try:
                return self.send(200, website("GET", "api/hats", timeout=10))
            except Exception:  # noqa: BLE001 - offline: no hats
                return self.send(200, {"on": False, "hats": {}})
        if url.path == "/api/forum":
            # User-requested (2026-11-09): the website's Forum in the hub too, read and written through the website
            # with this hub's zazuosu sign-in (it checks the limits and who may pin or delete).
            try:
                return self.send(200, website("GET", "api/forum" + (f"?{url.query}" if url.query else ""), timeout=10))
            except Exception:  # noqa: BLE001 - offline
                return self.send(200, {"threads": [], "me": None, "error": "Couldn't reach the forum."})
        if url.path == "/api/functions":
            # The Functions tab: every SDK function, read from sdk/botscape.py (the website shows the same).
            if str(ROOT / "sdk") not in sys.path:
                sys.path.append(str(ROOT / "sdk"))
            import sdk_docs
            return self.send(200, {"groups": sdk_docs.functions()})
        if url.path == "/api/news":
            # User-requested: the website's News in the hub too (zazuosu.com/osrs/api/news, cached a minute).
            # Signed in: the website's own answer says whether this account may write (the same one the web page uses;
            # the hub's separate /api/me check left zazu without "Write a post" while the website had it, 2026-12-06).
            if time.time() - NEWS["at"] > 60 or (zazuosu_token() and NEWS.get("adminAt", 0) < time.time() - 60):
                try:
                    got = website("GET", "api/news", timeout=8) if zazuosu_token() else (http("GET", NEWS_URL, timeout=8, auth=False) or {})
                    NEWS["posts"] = got.get("posts") or NEWS["posts"]
                    NEWS["at"] = time.time()
                    if "newsAdmin" in got:
                        NEWS_ADMIN["value"] = bool(got["newsAdmin"])
                        NEWS["adminAt"] = time.time()
                except Exception:  # noqa: BLE001 - offline: the last ones
                    pass
            return self.send(200, {"posts": NEWS["posts"], "newsAdmin": NEWS_ADMIN["value"] if zazuosu_token() else False})
        if url.path == "/api/arena":
            if urllib.parse.parse_qs(url.query).get("part") == ["tools"]:
                return self.send(200, arena_tools_state())
            return self.send(200, arena_state())
        if url.path == "/api/arena-progress":
            return self.send(200, arena_progress())
        if url.path == "/api/arena-bot":
            # A bot's profile (a leaderboard name or an opponent clicked).
            return self.send(200, arena_profile((urllib.parse.parse_qs(url.query).get("key") or [""])[0]))
        if url.path == "/api/arena-limits":
            # The GPU trainer's page (Train my bot): the biggest brain the arena's server takes.
            return self.send(200, {"maxBrainBytes": (arena_live_season() or {}).get("maxBrainBytes")})
        if ADMIN_HOOKS.get("get"):
            got = ADMIN_HOOKS["get"](url)
            if got:
                return self.send(*got)
        if url.path == "/api/inferno-brain":
            # The Inferno card (user-asked 2026-12-16): the server's brain and its runs against the script's.
            try:
                return self.send(200, gw("GET", "/inferno/brain", timeout=5) or {})
            except Exception:  # noqa: BLE001
                return self.send(200, {"brain": None, "stats": {}, "offline": True})
        if url.path.startswith("/api/hiscores/"):
            # One player's full stats (the highscores' name click, user-asked 2026-12-23): the gateway's /hiscores/<name>.
            name = urllib.parse.unquote(url.path.rsplit("/", 1)[-1])[:12]
            try:
                return self.send(200, gw("GET", "/hiscores/" + urllib.parse.quote(name), timeout=10) or {"error": "No such player"})
            except Exception:
                return self.send(200, {"error": "Server offline"})
        if url.path == "/api/hiscores":
            try:
                return self.send(200, gw("GET", "/hiscores", timeout=10) or {})
            except Exception:
                return self.send(200, {"error": "Server offline"})
        # User-requested 2026-11-19: the Timeline tab (the gateway's achievements feed; same on the web page).
        if url.path in ("/api/timeline", "/api/timeline/wealth", "/api/timeline/graph", "/api/halloffame"):
            try:
                return self.send(200, gw("GET", url.path.replace("/api", "", 1) + (f"?{url.query}" if url.query else ""), timeout=10) or {})
            except Exception:
                return self.send(200, {"error": "Server offline"})
        if url.path == "/api/quester":
            # The AIO Quester's picker (the website's api/quester: the quests open to this account, with progress).
            try:
                return self.send(200, website("GET", "api/quester" + (f"?{url.query}" if url.query else ""), timeout=10))
            except Exception:  # noqa: BLE001 - offline
                return self.send(200, {"quests": [], "error": "Couldn't reach the website."})
        if url.path == "/api/quest-journal":
            q = urllib.parse.parse_qs(url.query)
            who, quest = q.get("character", [""])[0], q.get("quest", [""])[0]
            try:
                return self.send(200, gw("GET", f"/players/{urllib.parse.quote(who)}/quest?name={urllib.parse.quote(quest)}") or {})
            except Exception as e:
                return self.send(200, {"error": str(e)})
        if url.path == "/api/output":
            after = int(urllib.parse.parse_qs(url.query).get("after", ["0"])[0])
            return self.send(200, RUNNER.since(after))
        name = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        for folder in (UI_DIR, ADMIN_DIR) if ADMIN_HOOKS else (UI_DIR,):
            path = (folder / name).resolve()
            if folder.resolve() in path.parents and path.is_file():
                types = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript",
                         ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".ttf": "font/ttf"}
                body = path.read_bytes()
                if name == "index.html" and ADMIN_HOOKS:
                    body = admin_page(body)
                if name == "index.html":
                    body = hub_page(body)
                return self.send(200, body, types.get(path.suffix, "application/octet-stream"))
        if name.startswith("ai-icons/"):   # the AI tools' item icons (tools/ai/icons), for the arena's loadouts
            icon = (AI_DIR / "icons" / urllib.parse.unquote(name[9:])).resolve()
            if (AI_DIR / "icons").resolve() in icon.parents and icon.is_file():
                return self.send(200, icon.read_bytes(), "image/png")
            return self.send(404, {"error": "not found"})
        # Artwork: /brand/... and /ui/... from assets/, anything else from assets/icons/.
        first, _, rest = name.partition("/")
        base = ROOT / "assets" / first if first in ("brand", "ui") and rest else ROOT / "assets" / "icons"
        asset = (base / (rest if base.name != "icons" else name)).resolve()
        if base.resolve() in asset.parents and asset.is_file():
            types = {".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}
            return self.send(200, asset.read_bytes(), types.get(asset.suffix, "application/octet-stream"))
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.own_address() or self.headers.get("Origin", f"http://{self.headers.get('Host')}").lower() \
                != f"http://{self.headers.get('Host')}".lower():
            return self.refuse("Only the hub's own page can do that.")
        if not secrets.compare_digest(self.headers.get("X-Hub-Token", "").encode(), HUB_TOKEN.encode()):
            return self.refuse("The hub was restarted: close its window and open it again.", stale=True)
        action = self.path.strip("/").removeprefix("api/")
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = {}
        if action == "account-settings":   # its answer is more than ok or an error
            return self.send(200, account_settings(body))
        handler = ACTIONS.get(action)
        if handler is None:
            return self.send(404, {"error": f"unknown action {action}"})
        try:
            error = handler(body)
        except Exception as e:
            error = str(e)
        self.send(200 if not error else 400, {"ok": not error, "error": error})


def no_password_prompts(profile):
    """User-reported (2026-11-11): Edge offered to save the hub's sign-in ("Save your password?"). The hub window's
    own Edge profile has its password manager off (the hub keeps its own sign-in)."""
    prefs = profile / "Default" / "Preferences"
    try:
        data = json.loads(prefs.read_text(encoding="utf-8")) if prefs.exists() else {}
    except (OSError, ValueError):
        return
    if data.get("credentials_enable_service") is False and (data.get("profile") or {}).get("password_manager_enabled") is False:
        return
    data["credentials_enable_service"] = False
    data.setdefault("profile", {})["password_manager_enabled"] = False
    data.setdefault("autofill", {})["profile_enabled"] = False
    try:
        prefs.parent.mkdir(parents=True, exist_ok=True)
        prefs.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def focus_hub_window():
    """Restore and bring the running hub's window ("BotScape Hub") to the front. False if there's none."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if buf.value == "BotScape Hub":
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(each, 0)
        if not found:
            return False
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)   # SW_RESTORE
        user32.keybd_event(0x12, 0, 0, 0)   # a tap of Alt lets this process take the foreground
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(hwnd)
        return True
    except (OSError, AttributeError):
        return False


def exe_knows(argument):
    """Does this install's BotScape.exe understand [argument]? An older one doesn't, and would start a second hub."""
    exe = ROOT / "BotScape.exe"
    try:
        return exe.is_file() and argument.encode("utf-16-le") in exe.read_bytes()
    except OSError:
        return False


def open_window():
    url = f"http://127.0.0.1:{PORT}/"
    # The hub's own window in BotScape.exe (HubHost.cs, WebView2): Windows shows BotScape Hub's icon and name from the
    # first moment, never Edge's (user-asked 2026-12-12). Exit code 3: no WebView2 runtime here, so the Edge window.
    if exe_knows("--hub-host") and (ROOT / "Microsoft.Web.WebView2.WinForms.dll").is_file():
        try:
            host = subprocess.Popen([str(ROOT / "BotScape.exe"), "--hub-host", url, str(ROOT)])
            try:
                host.wait(timeout=4)   # gone at once: no WebView2 (exit 3) or it couldn't start: the Edge window
            except subprocess.TimeoutExpired:
                return host
        except OSError:
            pass
    edge = find_edge()
    if edge:
        no_password_prompts(ROOT / ".launcher-window")
        # Its own profile, without Edge's first-run, sign-in, sync and restore prompts.
        window = subprocess.Popen([edge, f"--app={url}", "--window-size=1440,900",
                                 f"--user-data-dir={ROOT / '.launcher-window'}", "--no-first-run",
                                 "--no-default-browser-check", "--disable-sync", "--hide-crash-restore-bubble",
                                 "--disable-features=msImplicitSignin,msEdgeWelcomePage,EdgeSigninProfilePrompt"])
        # Favicon handles browser UI; Windows shell properties keep the taskbar
        # and pinned relaunch icon distinct from both Edge and the game client.
        # BotScape.exe does it at once when it can (--hub-window: no PowerShell compiling HubWindow.cs for seconds, which
        # left the sign-in screen with Edge's taskbar icon, user-reported 2026-12-12). An older exe doesn't know the
        # argument and would open a second hub, so it's only used when the exe has it.
        exe = ROOT / "BotScape.exe"
        try:
            if exe_knows("--hub-window"):
                subprocess.Popen([str(exe), "--hub-window", str(ROOT)], creationflags=NO_WINDOW)
            else:
                subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                  "-File", str(ROOT / "launcher" / "hub-window.ps1"), "-Root", str(ROOT)],
                                 creationflags=NO_WINDOW)
        except OSError:
            pass  # The hub can still use its favicon if native shell integration is unavailable.
        return window
    webbrowser.open(url)
    return None


def watch_parent(pid):
    """Embedded mode: exit (stopping the scripts on this PC) when the Zazuosu launcher closes."""
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if handle:
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
    RUNNER.stop_local()   # the server-side scripts keep running on the game server
    os._exit(0)


def stop_orphan_scripts():
    """User-reported: a hub that ended abruptly (closed, crashed, replaced by an update) left its
    scripts running, so a character had two or three AIOs at once walking it back and forth and
    taking each other's items from the shared bank. At start: stop this install's scripts whose
    hub or client is gone (one started by a live hub or game client keeps its parent and stays)."""
    query = ("$all = @{}; Get-CimInstance Win32_Process | % { $all[[int]$_.ProcessId] = $_ }; "
             "$all.Values | ? { $_.Name -like 'python*.exe' -and $_.CommandLine -like '*" +
             str(ROOT / "bots").replace("'", "''") + "*' -and -not $all.ContainsKey([int]$_.ParentProcessId) } | "
             "% { $_.ProcessId }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-c", query], capture_output=True, text=True,
                             timeout=30, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for pid in out.split():
        if pid.isdigit() and int(pid) != os.getpid():
            subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
            RUNNER.add(None, f"Stopped a script left running by a closed launcher (process {pid})", "stop")


def main_embedded():
    ThreadingHTTPServer.allow_reuse_address = False
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=stop_orphan_scripts, daemon=True).start()
    threading.Thread(target=WORLD.loop, daemon=True).start()
    threading.Thread(target=fast_client_loop, daemon=True).start()
    threading.Thread(target=arena_follow_latest, daemon=True).start()   # the active AI bot plays its newest save
    threading.Thread(target=zazuosu_sign_in, daemon=True).start()
    threading.Thread(target=script_sync_loop, daemon=True).start()
    remove_old_client_bat()
    parent = _arg("--parent-pid")
    if parent and parent.isdigit():
        watch_parent(int(parent))
    else:
        server_thread_wait()


# The server's own backup copies (LAUNCHER.pyw-backup-20261109-0130, manifest.json.bak-..., index.html-backup-...) that the
# download listed until 2026-12-12: about 280 files in every install (user-reported: "lots of launcher.pyw bak, manifest
# json ... in the folder where it's opened").
DOWNLOADED_BACKUP = re.compile(r"(?i)(backup|\.bak($|[-.]))")


def clean_downloaded_backups():
    """Deletes those copies, only the ones BotScape.exe downloaded itself (listed in installed.json): never a file the
    player made. They come off installed.json too."""
    record = ROOT / "installed.json"
    try:
        installed = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    junk = [p for p in installed if DOWNLOADED_BACKUP.search(p.rsplit("/", 1)[-1])]
    if not junk:
        return
    for p in junk:
        try:
            (ROOT / p).unlink(missing_ok=True)
        except OSError:
            continue
        installed.pop(p, None)
    try:
        record.write_text(json.dumps(installed), encoding="utf-8")
    except OSError:
        pass


def main():
    if EMBEDDED:
        return main_embedded()
    threading.Thread(target=clean_downloaded_backups, daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # Already running (this folder's hub or another one's): bring its window to the front (user-requested
        # 2026-11-12), or open one if it has none.
        if not focus_hub_window():
            open_window()
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=stop_orphan_scripts, daemon=True).start()
    if ZAZUOSU_ARG:
        # Opened from the Zazuosu launcher: sign in as the player's zazuosu account first.
        zazuosu_sign_in()
    threading.Thread(target=WORLD.loop, daemon=True).start()
    threading.Thread(target=fast_client_loop, daemon=True).start()
    threading.Thread(target=arena_follow_latest, daemon=True).start()   # the active AI bot plays its newest save
    if player_install() or git_clone():
        threading.Thread(target=update_check_loop, daemon=True).start()
    remove_old_client_bat()
    threading.Thread(target=reopen_game_clients, daemon=True).start()
    threading.Thread(target=script_sync_loop, daemon=True).start()
    window = open_window()
    if window is None:
        server_thread_wait()
        return
    window.wait()
    # Edge hands a new window to an already-open one and exits at once, so wait for every
    # launcher window to be gone, not just the process we started.
    while launcher_windows_open():
        time.sleep(3)
    # The window closed: stop the scripts this launcher runs on this PC, then exit. Server-side ones keep running on the
    # game server (they don't need this PC), as when the website's tab is closed.
    RUNNER.stop_local()
    server.shutdown()


def launcher_windows_open():
    """Is an Edge process using the launcher's window profile still running?"""
    query = ("@(Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
             "? { $_.CommandLine -like '*.launcher-window*' }).Count")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-c", query], capture_output=True, text=True,
                             timeout=20, creationflags=NO_WINDOW).stdout.strip()
        return int(out or 0) > 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def server_thread_wait():
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        RUNNER.stop_local()


# The admin's own tools (user-asked 2026-12-18: "have my own admin botscape-client which have these. So we dont push
# these Tools to the players"): launcher/admin (the AI Tools tab: the Inferno brain, Skills to 99) is only on the admin's
# PC. It's never in the players' download or the public client repo (build_package.py refuses to ship it), so players'
# hubs don't have its code at all. Its Python runs in this file's names and registers itself in ADMIN_HOOKS.
ADMIN_DIR = ROOT / "launcher" / "admin"
ADMIN_HOOKS = {}


def admin_page(html):
    """The hub's page with the admin's script and style (before the page's own script, so its tabs are there first)."""
    return html.replace(b"</head>", b'<link rel="stylesheet" href="/admin_ai.css">\n</head>', 1) \
        .replace(b"\n<script>", b'\n<script src="/admin_ai.js"></script>\n<script>', 1)


# admin_ai.py first (the others use its names), then each admin_*.py. A file that replaces one of the hub's functions
# says so in its REPLACES (admin_page); any other is a name clash and is printed: an admin item_icon(item_id) replaced the
# hub's item_icon(item, n) and the admin window's item pictures failed (2026-12-24).
for _admin in sorted(ADMIN_DIR.glob("admin_*.py"), key=lambda f: (f.name != "admin_ai.py", f.name)):
    _before = {k: v for k, v in globals().items() if callable(v)}
    globals().pop("REPLACES", None)
    exec(compile(_admin.read_text(encoding="utf-8"), str(_admin), "exec"), globals())
    for _name in sorted(k for k, v in _before.items() if globals().get(k) is not v and k not in globals().get("REPLACES", ())):
        print(f"{_admin.name} replaces the hub's {_name}(): give it another name (or list it in REPLACES)", file=sys.stderr)


if __name__ == "__main__":
    main()
