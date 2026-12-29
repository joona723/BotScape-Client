"""Server-side bots for the website and the hub (user-requested 2026-11-17): a script that has a server-side version
(ServerBots.kt in the game server) runs inside the game tick instead of as a Python process. ServerProc acts like
subprocess.Popen for it (poll, wait, terminate, pid, stdout lines), so the runner, its logs and the server monitor
treat it like any other bot.

The scripts with a server-side version: SERVER_SCRIPTS. BOTSCAPE_SERVER_SCRIPTS=0 runs everything as Python again.
"""
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# A new server script needs its name here too, or the web page and the hub run its Python file instead (Chinning,
# 2026-11-25: set up but never ran). hosting/linux/update.sh restarts the web page when this file changes.
SERVER_SCRIPTS = {"P2P Agility", "F2P Woodcutter", "P2P Woodcutter", "F2P Miner", "P2P Miner", "Mining", "Woodcutting", "Fishing", "Cooking", "Smithing", "Firemaking", "Fletching", "Prayer", "Thieving", "Agility", "Herblore", "Crafting", "Runecrafting", "Hunter", "Magic", "Construction", "Farming", "AIOFighter", "Slayer", "Wintertodt", "PestControl", "GearUp", "Collect", "BuyForTeam", "Unstuck", "Upgrade", "Clues", "Jewellery", "FightCaves", "Bosses", "Gauntlet", "AIOQuester", "Gather", "AIO", "Inferno", "Chinning", "ChaosAltar", "F2P Fisher", "P2P Fisher", "F2P Cooker", "P2P Cooker", "F2P Smither", "P2P Smither", "F2P Burner", "P2P Burner", "F2P Crafter", "P2P Crafter", "F2P Fighter", "P2P Fighter", "F2P Runecrafter", "P2P Runecrafter", "QuickChop", "QuickMine", "PyramidPlunder", "Cox"}
POLL_SECONDS = 2
HANDS_OVER = 9   # a server-side script's exit for "run the Python script instead" (ServerBotContext.handOver)


# Scripts whose server-side version takes the Python script's arguments (AIOFighter.py Cow --train Strength).
ARG_SCRIPTS = {"QuickChop", "QuickMine", "PyramidPlunder", "AIOFighter", "Slayer", "Wintertodt", "PestControl", "Collect", "BuyForTeam", "Upgrade", "FightCaves", "Bosses", "Gauntlet", "AIOQuester", "Gather", "AIO", "Inferno", "Chinning", "ChaosAltar", "Cox"}
# The AIO brain's flags a server-side version understands (or that change nothing there: --aio, --food only lift
# the level target, which server scripts don't have).
KNOWN_FLAGS = {"Hunter": {"--method", "Green salamander", "Orange salamander", "Red salamander", "Black salamander"}, "Thieving": {"--aio", "--coins"}, "Fishing": {"--food", "--method", "Monkfish", "--tempoross",
               # The members methods' test kits (fleet_kits METHOD_LEVELS, 2026-12-01).
               "Big net (Catherby)", "Slimy eels (Mort Myre)", "Frog spawn (Lumbridge Swamp Caves)", "Cave eels (Lumbridge Swamp Caves)",
               "Rainbow fish", "Barbarian fishing", "Lava eels (Taverley Dungeon)", "Karambwanji", "Karambwan", "Fishing Guild lobsters",
               "Fishing Guild swordfish", "Fishing Guild sharks", "Infernal eels (Mor Ul Rek)", "Anglerfish", "Minnows", "Dark crabs",
               "Dark crabs (Resource Area)", "Sacred eels (Zul-Andra)"}, "Magic": {"--spot", "dragons", "giants", "--bank-bones"}, "Cooking": {"--food"},
               "Runecrafting": {"--team", "--rune", "Air", "Mind", "Water", "Earth", "Fire", "Body", "Cosmic", "Chaos", "Astral", "Nature", "Law", "Death", "Blood", "Soul", "Wrath"},
               "F2P Runecrafter": {"--team", "--rune", "Air", "Mind", "Water", "Earth", "Fire", "Body", "Cosmic", "Chaos", "Astral", "Nature", "Law", "Death", "Blood", "Soul", "Wrath"}, "P2P Runecrafter": {"--team", "--gotr", "--rune", "Air", "Mind", "Water", "Earth", "Fire", "Body", "Cosmic", "Chaos", "Astral", "Nature", "Law", "Death", "Blood", "Soul", "Wrath", "--zmi"}, "Mining": {"--bronze", "--gold", "--coal", "--iron", "--essence", "--mithril", "--adamantite", "--runite", "--motherlode"},
               "Woodcutting": {"--tree", "Tree", "Oak", "Willow", "Teak", "Maple tree", "Mahogany", "Yew", "Magic tree"}}


_ALLOWED = {}   # token -> (allowed, when asked)
# Each skill script's methods, from the server's /serverbots (SkillMethods.kt): {script: [{name, level, args}]}. The pages'
# "Auto / Choose method" (user-requested 2026-12-01); a chosen method's args go along to the server.
METHODS = {}


def methods(gateway=None, token=None):
    """{script: [{name, level, args}]} (asked from the server when not known yet)."""
    if not METHODS and gateway:
        _ALLOWED.pop(token or "", None)
        _server_answer(gateway, token)
    return METHODS


def method_args(script, name, gateway=None, token=None):
    """The args for [script]'s method called [name], or None (Auto, or not one of its methods)."""
    for m in methods(gateway, token).get(script) or []:
        if m.get("name") == name:
            return [str(a) for a in m.get("args") or []]
    return None


def _server_answer(gateway, token):
    """GET /serverbots for this sign-in, asked at most every 5 minutes: (allowed for every script, the scripts every
    player may run). Unknown or unreachable: (False, empty), Python as before."""
    key = token or ""
    hit = _ALLOWED.get(key)
    if hit and time.time() - hit[1] < 300:
        return hit[0]
    try:
        status, answer = _call(gateway, token, "GET", "/serverbots", timeout=5)
        _ANSWERED[key] = status == 200
        answer = answer or {} if status == 200 else {}
        ok = (bool(answer.get("allowed")) and bool(answer.get("scripts")), set(answer.get("playerScripts") or []))
        if isinstance(answer.get("methods"), dict):
            METHODS.clear()
            METHODS.update(answer["methods"])
    except (OSError, ValueError):
        ok = (False, set())
    _ALLOWED[key] = (ok, time.time())
    return ok


_ANSWERED = {}   # sign-in -> whether the server answered /serverbots (unreachable: nothing is called unreleased)


def unreleased(gateway, token, script):
    """User-asked 2026-12-03: a Bot Scape script whose server-side version isn't open to this player yet (not released in
    the vote shop, not simba's group or an admin) doesn't start at all: no Python copy instead. The Lumby scripts and
    the player's own scripts aren't server scripts, so they're never this."""
    if script not in SERVER_SCRIPTS:
        return False
    full, for_players = _server_answer(gateway, token)
    if not _ANSWERED.get(token or ""):
        return False
    return not full and script not in for_players


def allowed(gateway, token, script=None):
    """User-requested (2026-11-18): only admins and simba's group get the server-side scripts for now; since 2026-11-26
    every player gets the server's playerScripts (the AIO Quester, which has no Python copy on a player's PC)."""
    full, for_players = _server_answer(gateway, token)
    return full or (script is not None and script in for_players)


def enabled(script, args=(), gateway=None, token=None):
    """Whether this run goes server-side: a script with a server-side version, args it understands, and (with a gateway
    given) a caller the server lets use them."""
    if os.environ.get("BOTSCAPE_SERVER_SCRIPTS", "1") == "0" or script not in SERVER_SCRIPTS:
        return False
    if gateway is not None and not allowed(gateway, token, script):
        return False
    # The spot tests (Fishing, Mining, Woodcutting --spot-test: one spot, rock or tree type) exist only server-side: the
    # Python scripts stopped at once with "unrecognized arguments" (all 92 fishing spot tests, 2026-12-01 06:17).
    if "--spot-test" in args:
        return True
    # A method chosen on the pages (SkillMethods.kt): its exact args.
    if any([str(a) for a in m.get("args") or []] == list(args) for m in METHODS.get(script) or []):
        return True
    return not args or script in ARG_SCRIPTS or set(args) <= KNOWN_FLAGS.get(script, set())


def aio_settings(script):
    """AIO.py's goals_from_options() for the server-side brain, which can't read the player's PC: the Run window's saved
    choices (.options.json next to AIO.py) over AIO.py's OPTIONS defaults. ["--settings", json] for ServerProc's args."""
    import ast
    from pathlib import Path
    script = Path(script)
    defaults = {}
    try:
        if script.exists():
            for node in ast.parse(script.read_text(encoding="utf-8")).body:
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "OPTIONS" for t in node.targets):
                    defaults = {k: v[1] for k, v in ast.literal_eval(node.value).items()}
        else:
            # No AIO.py any more (user-asked 2026-12-03, moved to the backup folder): server_scripts.json's options.
            catalog = json.loads((script.parent / "server_scripts.json").read_text(encoding="utf-8"))
            defaults = {o["key"]: o["default"] for o in catalog.get(script.stem, {}).get("options") or []}
    except (OSError, SyntaxError, ValueError):
        return []
    try:
        saved = json.loads((script.parent / ".options.json").read_text(encoding="utf-8")).get(script.name, {})
    except (OSError, ValueError, AttributeError):
        saved = {}
    opts = {k: saved.get(k, v) for k, v in defaults.items()}
    skills = ["Attack", "Strength", "Defence", "Hitpoints", "Ranged", "Magic", "Prayer", "Thieving", "Woodcutting", "Firemaking",
              "Fletching", "Fishing", "Cooking", "Mining", "Smithing", "Agility", "Runecraft", "Farming", "Hunter", "Crafting",
              "Herblore", "Slayer", "Construction"]
    try:
        settings = dict(goals={s: max(1, min(99, int(opts[s.lower()]))) for s in skills if int(opts.get(s.lower(), 0) or 0) > 0},
                        mode="balanced" if opts.get("balanced") else "fastest", block=max(5, min(180, int(opts.get("block") or 60))),
                        supplies=max(1, min(180, int(opts.get("supplies") or 30))), upgrades=bool(opts.get("upgrades", True)),
                        money=bool(opts.get("money", True)), quests=bool(opts.get("quests", True)),
                        minigames=bool(opts.get("minigames", False)))
    except (TypeError, ValueError):
        return []
    return ["--settings", json.dumps(settings)]


PUBLIC_GATEWAY = "http://botscape.zazuosu.com:7780"
SECURE_GATE = "https://zazuosu.com/osrs/gw"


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


def _call(gateway, token, method, path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "X-BotScape-Via": "server bot"}
    # The script that starts it (ScriptLocks on the gateway: the AIO brain hosting it is the same script).
    if os.environ.get("BOTSCAPE_SCRIPT_ID"):
        headers["X-BotScape-Script"] = os.environ["BOTSCAPE_SCRIPT_ID"]
    if token:
        headers["Authorization"] = "Bearer " + token
    if method == "POST" and isinstance(body, dict) and "password" in body:
        sent = secure_send(gateway + path, data, headers, timeout)
        if sent:
            try:
                return sent[0], json.loads(sent[1] or b"null")
            except ValueError:
                return sent[0], None
    req = urllib.request.Request(gateway + path, data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


class ServerProc:
    """A server-side bot run, shaped like subprocess.Popen. Raises RuntimeError when the server won't start it."""

    def __init__(self, gateway, character, script, main, password, token, minutes=24 * 60, args=(), attach=False):
        self.gateway, self.token = gateway, token
        self.character = character.lower()
        self.script = script
        self.path = "/bots/" + urllib.parse.quote(self.character)
        self.pid = 0
        self.code = None
        self.server = True
        self._lines = queue.Queue()
        self._done = threading.Event()
        self._since = 0
        self.stdout = iter(self._lines.get, None)
        self.attached = attach and self._attach(script)
        if self.attached:
            threading.Thread(target=self._follow, daemon=True, name=f"server-bot {self.character}").start()
            return
        status, answer = _call(gateway, token, "POST", self.path + "/serverbot",
                               {"script": script, "minutes": minutes, "main": main, "password": password,
                                "args": [str(a) for a in args]})
        if status != 202:
            raise RuntimeError((answer or {}).get("error") or f"the server didn't start {script} (HTTP {status})")
        threading.Thread(target=self._follow, daemon=True, name=f"server-bot {self.character}").start()

    def _attach(self, script):
        """The web page restarted (an update) and the character's run goes on in the game: followed again from its newest
        line, not started over (every website update stopped ~200 bots for 5-10 minutes, user-reported 2026-12-13)."""
        try:
            status, answer = _call(self.gateway, self.token, "GET", f"{self.path}/serverbot?since=0")
        except (OSError, ValueError):
            return False
        if status != 200 or not answer or not answer.get("running") or answer.get("script") != script:
            return False
        self._since = max([line["id"] for line in answer.get("lines") or []], default=0)
        return True

    def _follow(self):
        misses = 0
        while self.code is None:
            time.sleep(POLL_SECONDS)
            try:
                status, answer = _call(self.gateway, self.token, "GET", f"{self.path}/serverbot?since={self._since}")
            except (OSError, ValueError):
                status, answer = 0, None
            if status != 200 or not answer:
                # The game server restarting: the run is gone with it (the runner's resume starts it again).
                misses += 1
                if misses >= 15:
                    self._lines.put("Stopped: lost the game server")
                    self._finish(1)
                continue
            misses = 0
            # Another script started on this character from somewhere else (the player's hub, the website, another
            # page): the game replaced this run. It ends here as finished, so it leaves the bring-back list: roope's
            # website kept "F2P Miner" for Yayo after the hub started the Runecrafter, read its lines as its own, and put
            # the miner back over it after every restart (2026-12-22).
            other = answer.get("script")
            if answer.get("running") and other and other != self.script:
                self._lines.put(f"Replaced by {other}, started from somewhere else: this run ends here")
                self._finish(0)
                return
            for line in answer.get("lines") or []:
                self._since = max(self._since, line["id"])
                self._lines.put(line["text"])
            if not answer.get("running"):
                self._finish(answer.get("exit") if answer.get("exit") is not None else 1)

    def _finish(self, code):
        if self.code is None:
            self.code = code
            self._lines.put(None)
            self._done.set()

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self._done.wait(timeout)
        return self.code

    def terminate(self):
        try:
            _call(self.gateway, self.token, "POST", self.path + "/serverbot_stop", {})
        except OSError:
            pass

    kill = terminate
