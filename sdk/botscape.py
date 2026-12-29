"""Bot Scape SDK: drive a server-side bot through the local bot gateway.

    from botscape import run

    def main(bot):
        rock = bot.find_loc("Copper rocks")
        bot.interact_loc(rock, "Mine")
        bot.wait_until(lambda: bot.inv_count("Copper ore") > 0, timeout=30)

    run(main)

Group trading (two logged-in group members, controlled by the same script):

    main.trade_request(member.name)
    main.wait_ticks(2)
    member.trade_request(main.name)
    member.wait_ticks(2)
    main.trade_offer("Coins", 100)
    member.trade_offer("Lobster", 5)
    main.trade_accept()       # first screen
    member.trade_accept()
    main.trade_accept()       # confirmation screen
    member.trade_accept()
    assert main.trade_state()["screen"] == 0

Banking and organizing the bank (stand by a bank first):

    bot.open_bank()
    bot.bank_move(12, 0)                       # swap two bank slots; insert=True puts it in between
    bot.bank_sort("value", tab=0)              # name, value, stack_value, count, id or your own function
    bot.bank_new_tab(["Lobster", "Shark"])     # or bank_move_to_tab(items, tab)
    bot.bank_organize([re.compile("rune$"), ["Lobster", "Shark"]])   # the whole bank into tabs, sorted

Whole jobs in one line each (they find the place, walk there, and say why when they can't):

    bot.gather("Iron ore", 28)                 # mine, chop or fish; when_full="bank" goes on for good
    bot.make("Iron bar")                       # the furnace with the shortest walk; at="Edgeville" picks one
    bot.bank_trip(keep=[re.compile("pickaxe")], take={"Lobster": 10})
    bot.fight("Cow", kills=20, loot=["Cowhide"], eat_at=50)
    bot.talk_to("Cook", ["What's wrong?"])
    bot.pray_against()                         # the protection prayer against what's attacking it
    bot.attack_style()                         # how it attacks: "magic", "ranged" or "melee"
    bot.next_attack()                          # ticks until it can attack again
    bot.solve_barrows_puzzle()                 # the shapes on the Barrows chest room's door
    bot.places("furnace")                      # all of them, nearest first, to choose yourself
    bot.doing()                                # "idle", "walking", "working", "fighting", "talking" or "dead"

Bots are characters played by the server itself (no game client). Every action is sent as the
same click a real client would make, so the game's rules apply to bots exactly as to players.
Only the standard library is used.
"""

import collections
import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

GATEWAY = os.environ.get("BOT_GATEWAY", "http://127.0.0.1:7780")
ACTIVITY_URL = os.environ.get("BOT_ACTIVITY", "http://127.0.0.1:8080/api/activity")
SCRIPT_NAME = Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else ""
TICK = 0.6
ROOT = Path(__file__).resolve().parent.parent


class GatewayError(RuntimeError):
    pass


class CantDo(GatewayError):
    """Why a gather, make, fight, go_to... can't go on, in plain words: "Can't get Iron ore: You need a pickaxe..."."""


# Sign-in token from POST /auth (see sign_in); every other gateway call sends it.
TOKEN = os.environ.get("BOT_TOKEN")
# The name and password to sign in again with when the server forgets the token (it restarted).
CREDENTIALS = None

# Where the Slayer masters stand: (x, z, level, npc name in game). Aya stands in Burthorpe for
# Turael, Achtryn in Canifis for Mazchna.
SLAYER_MASTERS = {
    "Turael": (2931, 3536, 0, "Aya"),
    "Spria": (3091, 3267, 0, "Spria"),
    "Mazchna": (3510, 3510, 0, "Achtryn"),
    "Vannaka": (3145, 9914, 0, "Vannaka"),
    "Chaeldar": (2441, 4431, 0, "Chaeldar"),
    "Konar": (1308, 3786, 0, "Konar quo Maten"),
    "Nieve": (2432, 3423, 0, "Nieve"),
    "Duradel": (2868, 2983, 1, "Duradel"),
    "Krystilia": (3109, 3516, 0, "Krystilia"),
}


def sign_in(name, password):
    """Sign in with a character's name and password. The token covers its main and all clones."""
    global TOKEN, CREDENTIALS
    result = request("POST", "/auth", {"name": name, "password": password or ""})
    TOKEN = result["token"]
    if password:
        CREDENTIALS = (name, password)
    return TOKEN


# One script per character (user-requested 2026-11-19): the gateway holds each character for the newest script, by this
# id. Set once and inherited by the scripts this one starts (the AIO brain's blocks), so they count as the same script.
SCRIPT_ID = os.environ.setdefault("BOTSCAPE_SCRIPT_ID", uuid.uuid4().hex)


class ScriptTakenOver(SystemExit):
    """Another script took the character over (the gateway's 409 "busy"): this one ends quietly (exit 0)."""


_VIA = f"{os.path.splitext(os.path.basename(sys.argv[0] or 'script'))[0][:14] or 'script'} {os.getpid()}"


class _NotSent(OSError):
    """The connection never opened: nothing reached the server, so trying again is safe."""


_CONN = threading.local()


def _send(method, path, data, headers, timeout):
    """(status, body) over one kept-alive connection per thread. User-reported: WMI Provider Host took the
    server PC's CPU; netstat showed 11,194 connections on the gateway port: every request opened a new one
    (urllib closes it), and Windows keeps each closed one for 2 minutes."""
    url = urllib.parse.urlsplit(GATEWAY)
    conn = getattr(_CONN, "conn", None)
    if conn is None or _CONN.url != (url.scheme, url.netloc):
        kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = kind(url.netloc, timeout=timeout)
        _CONN.conn, _CONN.url = conn, (url.scheme, url.netloc)
    conn.timeout = timeout
    for attempt in range(2):
        reused = conn.sock is not None
        if not reused:
            try:
                conn.connect()
            except OSError as e:
                conn.close()
                raise _NotSent(str(e)) from None
        conn.sock.settimeout(timeout)
        try:
            conn.request(method, url.path.rstrip("/") + path, body=data, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.will_close:
                conn.close()
            return resp.status, body
        except (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            conn.close()
            # The server dropped an idle kept-alive connection before reading the request: send it again once
            # on a new one. On a fresh connection that's a real failure.
            if not reused or attempt:
                raise _NotSent("connection closed by the server") from None
        except BaseException:
            conn.close()
            raise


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


def request(method, path, body=None, timeout=15, _retry=True, _attempt=1):
    data = None if body is None else json.dumps(body).encode()
    # The server's login log shows how characters sign in (user-requested): scripts unless told otherwise.
    # The script and its process id (the server names them when a second driver cuts a trip short).
    headers = {"Content-Type": "application/json", "X-BotScape-Via": os.environ.get("BOTSCAPE_VIA") or _VIA,
               "X-BotScape-Script": SCRIPT_ID}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    try:
        secret = method == "POST" and isinstance(body, dict) and "password" in body
        status, raw = (secret and secure_send(GATEWAY.rstrip("/") + path, data, headers, timeout)) or _send(method, path, data, headers, timeout)
    except _NotSent as e:
        # A connection that never opened (timed out, refused, reset) means nothing was sent: try again a
        # few times before giving up. One failed connect stopped whole runs and the AIO then paused that
        # skill for 30 minutes (2026-11-01: dozens of "timed out" stops in an hour).
        if _attempt < 4:
            time.sleep(2 * _attempt)
            return request(method, path, body, timeout, _retry, _attempt + 1)
        raise GatewayError(f"Bot gateway is not reachable at {GATEWAY} ({e}). Is the server running?") from None
    except TimeoutError:
        # No answer in time: a GET (reading the state) is safe to ask again; an action might have happened.
        if method == "GET" and _attempt < 3:
            return request(method, path, body, timeout, _retry, _attempt + 1)
        raise
    if status == 429 and _attempt < 30:
        # The server's flood protection (too many requests from this connection): wait as long as it says, then
        # carry on, instead of stopping the script (user-requested 2026-11-10: no false bans for players).
        try:
            wait = int(re.search(r"(\d+) s", json.loads(raw or b"{}").get("error", "")).group(1))
        except (AttributeError, ValueError, TypeError):
            wait = 10
        time.sleep(min(60, max(1, wait)))
        return request(method, path, body, timeout, _retry, _attempt + 1)
    if status >= 400:
        if status == 401 and _retry and CREDENTIALS and path != "/auth":
            # The server restarted (an update) and forgot our token: sign in again and carry on.
            sign_in(*CREDENTIALS)
            return request(method, path, body, timeout, _retry=False)
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            payload = {}
        if status == 409 and isinstance(payload, dict) and payload.get("busy"):
            # Another script started on this character after us: it has it now (not a hiccup to retry).
            print(payload.get("error") or "Another script took this character over: stopping.", flush=True)
            raise ScriptTakenOver(0)
        raise GatewayError((payload.get("error") if isinstance(payload, dict) else None) or f"HTTP {status} for {path}")
    return json.loads(raw or b"null")


def report_activity(name, text, script=SCRIPT_NAME):
    """Tell the live map, manager and client what a character is doing (empty text clears it)."""
    def send():
        try:
            data = json.dumps({"name": name, "text": text, "script": script}).encode()
            headers = {"Content-Type": "application/json"}
            if TOKEN:   # the map service believes a character's own group only
                headers["Authorization"] = "Bearer " + TOKEN
            req = urllib.request.Request(ACTIVITY_URL, data=data, method="POST", headers=headers)
            urllib.request.urlopen(req, timeout=2).close()
        except Exception:
            pass  # the map server being down must never break a script
    import threading
    threading.Thread(target=send, daemon=True).start()


def _q(name):
    return urllib.request.quote(name.lower())


def read_env(main):
    """bots/<main>/bot.env as a dict."""
    env = {}
    path = ROOT / "bots" / main / "bot.env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def _matcher(pattern):
    if pattern is None:
        return lambda _name: True
    if isinstance(pattern, re.Pattern):
        return lambda name: bool(name) and bool(pattern.search(name))
    wanted = pattern.lower()
    return lambda name: bool(name) and name.lower() == wanted


def _swaps(slots, now, wanted):
    """The fewest swaps [(slot, slot)] that turn the items `now` (in `slots`) into the order `wanted`."""
    now, moves = [id(i) for i in now], []
    where = {item: n for n, item in enumerate(now)}
    for n, item in enumerate(map(id, wanted)):
        m = where[item]
        if m != n:
            moves.append((slots[m], slots[n]))
            now[m] = now[n]
            where[now[m]] = m
            now[n] = item
    return moves


def _bank_group(group):
    """A test for one of bank_organize's groups: a name, a regex, a function of the item, or a list of those."""
    if callable(group):
        return group
    if isinstance(group, (list, tuple, set)):
        tests = [_bank_group(g) for g in group]
        return lambda item: any(t(item) for t in tests)
    match = _matcher(group)
    return lambda item: match(item.get("placeholder") or item["name"])


# What bot.places, bot.go_to and bot.make know by a word: (names, options, "loc" or "npc" only). Anything else goes by its name.
PLACES = {
    "bank": ((), ("Bank",), None),
    "deposit box": (("Bank Deposit Box", "Bank Deposit Chest"), ("Deposit",), "loc"),
    "furnace": (("Furnace", "Small furnace"), ("Smelt",), "loc"),
    "anvil": (("Anvil",), ("Smith",), "loc"),
    "range": (("Range", "Cooking range", "Stove", "Cooking stove", "Cooker", "Clay oven", "Oven"), ("Cook",), "loc"),
    "spinning wheel": (("Spinning wheel",), ("Spin",), "loc"),
    "loom": (("Loom",), ("Weave",), "loc"),
    "altar": (("Altar",), ("Pray-at", "Pray"), "loc"),
    "water": (("Sink", "Well", "Fountain", "Waterpump", "Water pump"), (), "loc"),
}

# What bot.gather knows: item -> (what it comes from, the option, which spots have it by their options).
_ROCK = lambda name: ((name,), "Mine", None)
_TREE = lambda *names: (names, "Chop down", None)
GATHER = {
    "clay": _ROCK("Clay rocks"), "copper ore": _ROCK("Copper rocks"), "tin ore": _ROCK("Tin rocks"), "iron ore": _ROCK("Iron rocks"),
    "silver ore": _ROCK("Silver rocks"), "coal": _ROCK("Coal rocks"), "gold ore": _ROCK("Gold rocks"),
    "mithril ore": _ROCK("Mithril rocks"), "adamantite ore": _ROCK("Adamantite rocks"), "runite ore": _ROCK("Runite rocks"),
    "logs": _TREE("Tree", "Dead tree"), "oak logs": _TREE("Oak tree"), "willow logs": _TREE("Willow tree"), "teak logs": _TREE("Teak tree"),
    "maple logs": _TREE("Maple tree"), "mahogany logs": _TREE("Mahogany tree"), "yew logs": _TREE("Yew tree"), "magic logs": _TREE("Magic tree"),
    # Shrimps come from the spots with Net and Bait. Not monkfish: some spots with the same options as theirs give bass
    # (1200, 3737; tried 2026-12-23), so the options don't tell them apart.
    "raw shrimps": (("Fishing spot",), "Net", lambda ops: "Bait" in ops), "raw anchovies": (("Fishing spot",), "Net", lambda ops: "Bait" in ops),
    "raw sardine": (("Fishing spot",), "Bait", None), "raw herring": (("Fishing spot",), "Bait", None),
    "raw trout": (("Rod Fishing spot",), "Lure", None), "raw salmon": (("Rod Fishing spot",), "Lure", None),
    "raw pike": (("Rod Fishing spot",), "Bait", None), "raw lobster": (("Fishing spot",), "Cage", None),
    # Tuna and swordfish come from the lobster spots, sharks from the other harpoon ones.
    "raw tuna": (("Fishing spot",), "Harpoon", lambda ops: "Cage" in ops), "raw swordfish": (("Fishing spot",), "Harpoon", lambda ops: "Cage" in ops),
    "raw shark": (("Fishing spot",), "Harpoon", lambda ops: "Big Net" in ops),
    "raw mackerel": (("Fishing spot",), "Big Net", None), "raw cod": (("Fishing spot",), "Big Net", None), "raw bass": (("Fishing spot",), "Big Net", None),
}

# The anvil's items, and its buttons that aren't called like the item.
SMITHING = re.compile(r"^(bronze|iron|steel|mithril|adamant|rune) (dagger|sword|scimitar|longsword|2h sword|axe|mace|warhammer|battleaxe|claws|"
                      r"chainbody|platelegs|plateskirt|platebody|nails|med helm|full helm|sq shield|kiteshield|dart tip|arrowtips|knife|bolts \(unf\)|limbs)$", re.I)
SMITH_BUTTONS = {"2h sword": "2h", "sq shield": "squareshield", "med helm": "medhelm", "full helm": "fullhelm", "dart tip": "darttips",
                 "arrowtips": "arrowheads", "knife": "knives", "bolts (unf)": "bolts"}
ATTACK_STYLES = {"accurate": 0, "attack": 0, "aggressive": 1, "strength": 1, "controlled": 2, "shared": 2, "defensive": 3, "defence": 3}

# Towns by name, for at="Edgeville", near="Falador", avoid=["Al Kharid"] and bot.go_to("Varrock").
TOWNS = {
    "lumbridge": (3222, 3218, 0), "draynor": (3093, 3244, 0), "varrock": (3213, 3424, 0), "grand exchange": (3164, 3487, 0),
    "edgeville": (3094, 3496, 0), "barbarian village": (3082, 3420, 0), "falador": (2965, 3379, 0), "port sarim": (3029, 3217, 0),
    "rimmington": (2957, 3214, 0), "al kharid": (3293, 3180, 0), "taverley": (2895, 3440, 0), "burthorpe": (2899, 3544, 0),
    "catherby": (2809, 3436, 0), "seers' village": (2725, 3485, 0), "camelot": (2757, 3478, 0), "ardougne": (2662, 3305, 0),
    "yanille": (2606, 3093, 0), "gnome stronghold": (2461, 3444, 0), "fishing guild": (2611, 3393, 0), "rellekka": (2660, 3657, 0),
    "canifis": (3494, 3483, 0), "port phasmatys": (3688, 3490, 0), "mort'ton": (3489, 3288, 0), "nardah": (3428, 2892, 0),
    "pollnivneach": (3359, 2965, 0), "shantay pass": (3304, 3123, 0), "musa point": (2914, 3173, 0), "brimhaven": (2758, 3178, 0),
    "tai bwo wannai": (2790, 3065, 0), "shilo village": (2852, 2955, 0), "castle wars": (2440, 3089, 0), "tree gnome village": (2525, 3167, 0),
}
NEAR_TOWN = 60      # tiles: a place this near a town's middle is that town's

# The game's answers that mean trying again is no use.
_NEEDS = re.compile(r"you need (an? |at least|some |to |\d)|you (don't|do not) have|level of (at least )?\d+|isn't in Bot Scape yet|not a high enough|can't smelt|cannot smelt", re.I)


def _text(what):
    return what.pattern if isinstance(what, re.Pattern) else str(what)


def _is_spot(where):
    return isinstance(where, (tuple, list)) and len(where) in (2, 3) and all(isinstance(n, int) for n in where)


def _spot(where):
    """A town's name, (x, z[, level]) or a place as (x, z, level)."""
    if isinstance(where, str):
        spot = TOWNS.get(where.lower())
        if spot is None:
            raise CantDo(f"I don't know a town called {where}. Known: {', '.join(t.title() for t in sorted(TOWNS))}; or give (x, z)")
        return spot
    if isinstance(where, dict):
        return where["x"], where["z"], where.get("level", 0)
    if not _is_spot(where):
        raise CantDo(f"{where!r} isn't a place: a town's name or (x, z) or (x, z, level)")
    return where[0], where[1], where[2] if len(where) > 2 else 0


def _town(x, z):
    """The town (x, z) is in or under, or None."""
    if z >= 6400:
        z -= 6400
    name, away = min(((n, max(abs(x - t[0]), abs(z - t[1]))) for n, t in TOWNS.items()), key=lambda t: t[1])
    return name.title().replace("'S", "'s").replace("'T", "'t") if away <= NEAR_TOWN else None


def _loadouts(new=None):
    """The saved loadouts ({character: {name: [items]}}), in .loadouts.json next to the script."""
    file = Path(sys.argv[0] or ".").resolve().parent / ".loadouts.json"
    if new is not None:
        file.write_text(json.dumps(new, indent=1), encoding="utf-8")
        return new
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def xp_at(level):
    """The xp a level starts at (99 is 13,034,431)."""
    return int(sum(int(n + 300 * 2 ** (n / 7)) for n in range(1, level)) / 4)


# A monster's attack style: the prayer that stops it and the Prayer level it takes.
PROTECTION = {"magic": ("Protect from Magic", 37), "ranged": ("Protect from Missiles", 40), "melee": ("Protect from Melee", 43)}


def _style_of(foe, praying=None, shield=False):
    """The attack style to pray against for one monster (from the state's npcs), or None when it isn't known."""
    styles = foe.get("styles") or []
    if len(styles) == 1:
        return styles[0] if styles[0] in PROTECTION else None
    # A dragon's magic is its fire, which the shield takes: its bite is what's left.
    if shield and set(styles) == {"magic", "melee"} and re.search(r"dragon|elvarg", foe.get("name") or "", re.I):
        return "melee"
    if foe.get("attackStyle") in PROTECTION:
        return foe["attackStyle"]
    # No attack seen yet: the prayer that's on already is as good as another, else magic, then ranged (they reach further).
    able = [s for s in PROTECTION if s in styles]
    return praying if praying in able else able[0] if able else None


class Bot:
    def __init__(self, name, password=None):
        self.name = name.lower()
        # The name players see, for messages: a group member's login is hidden ("g_ab12cd34"). The hub and the
        # website pass it (BOT_DISPLAY) when this script runs on that character.
        shown = os.environ.get("BOT_DISPLAY", "")
        self.shown = shown if shown and self.name == os.environ.get("RS_BOT", "").lower() else self.name
        self.password = password
        # The password is the main's (bot.env), so sign in as the main: its token covers every clone. Signing in
        # as the clone checked the main's password against the clone's own and failed (problems log 2026-11-09:
        # after a restart 4 clones got "Wrong character name or password" and locked 127.0.0.1 out for everyone).
        self.account = (os.environ.get("BOT_MAIN") or self.name).lower()
        global CREDENTIALS
        if password and CREDENTIALS is None:
            CREDENTIALS = (self.account, password)
        self._state = None
        self._chat_seen = 0
        self._refused = None       # the last refused action, logged once
        self._logged_out = False   # the script's own logout(): not logged back in after it
        self._shut = set()         # furnaces, ranges... this character may not use (_check_needs)

    # --- session -----------------------------------------------------------------------------

    def login(self, timeout=60):
        """Sign in, log in (if not already online) and wait until the bot is in the world."""
        self._logged_out = False
        if not TOKEN:
            if not self.password:
                raise GatewayError(f"No password for {self.shown}: put PASSWORD=... in bot.env")
            sign_in(self.account, self.password)
        # Only one script runs on a character (user-requested 2026-11-19): this newest one takes it over, and one
        # still running on it stops at its next action (an older server without it: nothing to do).
        try:
            taken = request("POST", f"/bots/{_q(self.name)}/claim")
            if isinstance(taken, dict) and taken.get("took_over_from"):
                print(f"Took {self.shown} over from another script ({taken['took_over_from']}): that one stops.", flush=True)
        except GatewayError:
            pass
        status = self.status()
        if status != "online":
            if not self.password:
                raise GatewayError(f"No password for {self.shown}: put PASSWORD=... in bot.env")
            request("POST", f"/bots/{_q(self.name)}/login", {"password": self.password})
        end = time.time() + timeout
        while time.time() < end:
            data = request("GET", f"/bots/{_q(self.name)}/state")
            if data["status"] == "online" and data["state"]:
                self._state = data["state"]
                return self
            if data["status"] == "error":
                raise GatewayError(data["error"])
            time.sleep(0.5)
        raise GatewayError(f"{self.shown} did not log in within {timeout}s")

    def logout(self):
        self._logged_out = True
        request("POST", f"/bots/{_q(self.name)}/logout")

    # Seconds between login tries while the server is away (user-asked 2026-12-08: never give up, keep trying until
    # we're in). 10 s: quick, and well under the gateway's flood limit.
    RELOGIN_EVERY = 10
    # Answers that won't change by trying again: stop, or the tries would lock the player's IP out (the 2026-11-09 lockout).
    RELOGIN_FATAL = re.compile(r"password|banned|locked|not allowed|no such (character|account)", re.I)

    @staticmethod
    def _server_gone(message):
        """The server went away or logged the character out (a restart or an update), not a script's mistake."""
        return bool(re.search(r"not reachable|is offline|Bot is offline|No such bot|is not online", message or ""))

    def _back_online(self, why):
        """A restart or an update saves and logs everyone out, then the server answers "offline" for a minute or two
        before it stops: a player's own script stopped there and the hub didn't start it again (pigeonscape's Giant
        Frog Killer and Bone Burier after the 03:15 update, 2026-12-08). Waits for the server, logs in again and
        carries on, however long the server is away (user-asked: never stop, keep logging in until we're in). Not after
        the script's own logout(), nor when the server refuses the login itself (a wrong password, a ban). Whether it's
        back online."""
        if self._logged_out:
            return False
        print(f"{self.shown} was logged out by the server ({why}): logging back in when it's back...", flush=True)
        tries = 0
        while True:
            time.sleep(self.RELOGIN_EVERY)
            tries += 1
            try:
                self.login()
            except GatewayError as e:
                if self.RELOGIN_FATAL.search(str(e)) and not self._server_gone(str(e)):
                    print(f"{self.shown}: the server won't let us back in ({e}): stopping.", flush=True)
                    return False
                if tries % 30 == 0:   # a line every 5 minutes, so the log shows it's still trying
                    print(f"{self.shown}: still waiting for the server ({tries * self.RELOGIN_EVERY // 60} min): {e}", flush=True)
                continue
            except OSError as e:   # anything the network throws while the server is down: try again
                if tries % 30 == 0:
                    print(f"{self.shown}: still waiting for the server ({tries * self.RELOGIN_EVERY // 60} min): {e}", flush=True)
                continue
            print(f"{self.shown} is back online: carrying on.", flush=True)
            return True

    def status(self):
        for bot in request("GET", "/bots"):
            if bot["name"] == self.name:
                return bot["status"]
        return "offline"

    # --- state -------------------------------------------------------------------------------

    def state(self):
        """The latest snapshot (the server refreshes it every game tick)."""
        for attempt in (1, 2):
            try:
                data = request("GET", f"/bots/{_q(self.name)}/state")
            except GatewayError as e:
                if attempt == 1 and self._server_gone(str(e)) and self._back_online(str(e)):
                    continue
                raise
            if data["status"] == "online":
                break
            why = f"{self.shown} is {data['status']}" + (f": {data['error']}" if data["error"] else "")
            if attempt == 1 and data["status"] == "offline" and self._back_online(why):
                continue
            raise GatewayError(why)
        # Once, not on every look at the state until the next action.
        if data.get("lastActionError") != self._refused:
            self._refused = data.get("lastActionError")
            if self._refused:
                self.log(f"(action refused: {self._refused})")
        self._state = data["state"]
        return self._state

    @property
    def player(self):
        return self.state()["player"]

    @property
    def position(self):
        p = self.player
        return p["x"], p["z"], p["level"]

    def inventory(self):
        return self.state()["inventory"]

    def bank(self):
        return self.state()["bank"]

    def stats(self):
        return self.state()["stats"]

    def level(self, skill):
        return self.stats()[skill.lower()]["base"]

    def xp(self, skill):
        return self.stats()[skill.lower()]["xp"]

    def inv_items(self, pattern=None):
        match = _matcher(pattern)
        return [item for item in self.inventory() if match(item["name"])]

    def inv_count(self, pattern=None):
        return sum(item["count"] for item in self.inv_items(pattern))

    def inv_full(self):
        return len(self.inventory()) >= 28

    def dialog(self):
        return self.state().get("dialog")

    def find_loc(self, pattern=None, option=None):
        """Nearest object matching name (exact, case-insensitive) or a compiled regex."""
        return self._nearest(self.state()["locs"], pattern, option)

    def find_npc(self, pattern=None, option=None):
        return self._nearest(self.state()["npcs"], pattern, option)

    def find_ground_item(self, pattern=None):
        return self._nearest(self.state()["groundItems"], pattern, None)

    def find_locs(self, pattern=None, option=None):
        return self._filter(self.state()["locs"], pattern, option)

    def find_npcs(self, pattern=None, option=None):
        return self._filter(self.state()["npcs"], pattern, option)

    @staticmethod
    def _filter(entities, pattern, option):
        match = _matcher(pattern)
        result = [e for e in entities if match(e.get("name"))]
        if option:
            result = [e for e in result if _op_index(e.get("ops"), option)]
        return result

    def _nearest(self, entities, pattern, option):
        found = self._filter(entities, pattern, option)
        return min(found, key=lambda e: e.get("distance", 0)) if found else None

    def new_messages(self):
        """Chatbox messages received since the last call."""
        messages = request("GET", f"/bots/{_q(self.name)}/chat?since={self._chat_seen}")
        if messages:
            self._chat_seen = messages[-1]["id"]
        return [m["text"] for m in messages]

    # --- actions -----------------------------------------------------------------------------

    def act(self, *actions):
        """Queue raw gateway actions for the next game tick."""
        self._refused = None
        try:
            request("POST", f"/bots/{_q(self.name)}/action", list(actions))
        except GatewayError as e:
            # Logged out by a restart: back in, and the same click again.
            if not (self._server_gone(str(e)) and self._back_online(str(e))):
                raise
            request("POST", f"/bots/{_q(self.name)}/action", list(actions))

    def walk(self, x, z):
        self.act({"type": "walk", "x": x, "z": z})

    def trade_state(self):
        """Trade screen (0/1/2), partner, both offers/acceptances, values and requests."""
        return self.state().get("trade") or {"screen": 0, "requests": []}

    def trade_request(self, name):
        """Walk to a nearby player and request/accept their fresh trade invitation."""
        target = next((p for p in self.state()["players"]
                       if p["name"].casefold() == name.casefold()), None)
        if target is None:
            raise GatewayError(f"Trade partner {name!r} is not nearby.")
        self.act({"type": "trade_request", "index": target["index"]})

    def trade_offer(self, item, quantity=1):
        """Offer an inventory item by name/id (or a snapshot item with a slot)."""
        if isinstance(item, dict):
            slot = item["slot"]
        else:
            found = next((obj for obj in self.state()["inventory"]
                          if obj["id"] == item or obj["name"].casefold() == str(item).casefold()), None)
            if found is None:
                raise GatewayError(f"No {item!r} in inventory.")
            slot = found["slot"]
        self.act({"type": "trade_offer", "slot": slot, "quantity": quantity})
        self.wait_ticks(1)

    def trade_remove(self, slot, quantity=1):
        """Remove items by offer slot from trade_state()['offer']."""
        self.act({"type": "trade_remove", "slot": slot, "quantity": quantity})
        self.wait_ticks(1)

    def trade_accept(self):
        """Accept the currently visible screen; call again to confirm the second screen."""
        screen = self.trade_state()["screen"]
        self.act({"type": "trade_accept", "screen": screen})
        self.wait_ticks(1)

    def trade_decline(self):
        """Cancel the trade or outgoing request, retaining all offered items."""
        self.act({"type": "trade_decline"})
        self.wait_ticks(1)

    def walk_to(self, x, z, tolerance=1, timeout=60, level=None):
        """Get within `tolerance` tiles of (x, z): a short walk, or a world trip when it's far."""
        px, pz, plevel = self.position
        if max(abs(px - x), abs(pz - z)) > 15 or (level is not None and level != plevel):
            return self.travel(x, z, level=level, tolerance=tolerance, timeout=max(timeout, 600))
        end = time.time() + timeout
        while time.time() < end:
            px, pz, _ = self.position
            if max(abs(px - x), abs(pz - z)) <= tolerance:
                return True
            self.walk(x, z)
            self.wait_ticks(3)
        return False

    def run_on(self, min_energy=10):
        """Turns running on (the run orb by the minimap) when it's off and there's at least
        min_energy % run energy. Returns True if running."""
        p = self.player
        if p.get("running"):
            return True
        if (p.get("runEnergy") or 0) < min_energy:
            return False
        self.click("orbs:runbutton")
        self.wait_ticks(1)
        return bool(self.player.get("running"))

    def travel(self, x, z, level=None, tolerance=1, timeout=600, teleport=True):
        """Go anywhere in the world: the server plans the route (doors, stairs, ladders, caves)
        and walks it. Returns True on arrival, False if there's no route or it gave up. teleport=False: never Home
        Teleport out of a "No route" (inside a quest area, where it throws the progress away)."""
        try:
            self.run_on()   # user-requested: run whenever there's energy
        except GatewayError:
            pass
        action = {"type": "travel", "x": x, "z": z, "tolerance": tolerance}
        if level is not None:
            action["level"] = level
        previous = (self.state().get("travel") or {}).get("id")
        self.act(action)
        end = time.time() + timeout
        last = None
        _restarts = 0
        _unstuck = False
        while time.time() < end:
            trip = self.state().get("travel") or {}
            # The new trip hasn't started yet (an earlier trip to the same place doesn't count).
            if (trip.get("target") or [None, None])[:2] != [x, z] or (previous is not None and trip.get("id") == previous):
                self.wait_ticks(1)
                continue
            status, message = trip.get("status"), trip.get("message")
            if message and message != last:
                self.log(f"Travel: {message}")
                last = message
            if status == "arrived":
                return True
            if status == "failed":
                # Cut short by the character's game client opening, closing or reconnecting (a hub update
                # reopens them): not a failed route, so walk on. Those cost a 30-minute pause of the skill
                # as "Stopped" (server log: "trip ... stopped (logout or client change)").
                if message == "Stopped" and _restarts < 3:
                    _restarts += 1
                    self.wait_ticks(2)
                    previous = trip.get("id")
                    self.act(action)
                    continue
                # Places the planner can't leave by itself: the rune essence mine and some upstairs rooms
                # (server script-problems log 2026-11-10: "No route to 3013, 3355" from Falador castle's floor 2
                # and from the essence mine, again and again, in Construction, Farming, Mining...).
                if not _unstuck and (self._unstick(level) or (teleport and str(message).startswith("No route") and self._home_teleport())):
                    _unstuck = True
                    previous = trip.get("id")
                    self.act(action)
                    continue
                return False
            self.wait_ticks(2)
        self.act({"type": "stop_travel"})
        return False

    def _unstick(self, target_level=None):
        """Out of the rune essence mine (its portals) or down to the ground floor (the nearest stairs or ladder
        down). True if the bot moved somewhere the route planner can start from."""
        def first_op(entity, names):
            ops = [o.lower() for o in (entity.get("ops") or []) if o]
            return next((n for n in names if n.lower() in ops), None)

        def in_mine():
            x, z, _ = self.position
            return 2880 <= x < 2944 and 4800 <= z < 4864

        if in_mine():
            self.log("Travel: taking the portal out of the essence mine")
            for _ in range(4):
                portals = self.find_locs("Portal") + self.find_npcs("Portal")
                portal = next((p for p in portals if first_op(p, ("Use", "Enter", "Exit"))), None)
                if portal is None:
                    return False
                act = self.interact_npc if "index" in portal else self.interact_loc
                act(portal, first_op(portal, ("Use", "Enter", "Exit")))
                for _ in range(10):
                    self.wait_ticks(1)
                    if not in_mine():
                        return True
            return False
        moved = False
        downs = ("Climb-down", "Climb down", "Go-down", "Walk-down")
        for _ in range(4):
            level = self.position[2]
            # Only down towards where it's going (quest drill 2026-11-10: talking to Sanfew upstairs, a "No route" to
            # him took the bot downstairs, away from him).
            if level == 0 or (target_level is not None and level <= target_level):
                break
            x, z, _ = self.position
            # simba's group 2026-11-14: left on Captain Tock's deck at Corsair Cove (floor 1) after The Corsair Curse,
            # the bot climbed the ship's ladder into the hold again and again ("No route" for Herblore, Hunter,
            # Construction). A ship's way ashore is its gangplank.
            planks = [l for l in self.find_locs(re.compile(r"(?i)^gangplank$")) if first_op(l, ("Cross",))
                      and l.get("level", level) == level
                      and abs(l["x"] - x) + abs(l["z"] - z) <= 12]
            stairs = planks or [l for l in self.find_locs(re.compile(r"(?i)staircase|stairs|ladder")) if first_op(l, downs)]
            if not stairs:
                break
            near = min(stairs, key=lambda l: abs(l["x"] - x) + abs(l["z"] - z))
            self.log(f"Travel: climbing down the {str(near.get('name', 'stairs')).lower()} (floor {level})")
            self.interact_loc(near, first_op(near, ("Cross",) if planks else downs))
            for _ in range(15):
                self.wait_ticks(1)
                if self.position[2] != level:
                    moved = True
                    break
            else:
                break
        return moved

    def _home_teleport(self):
        """Home Teleport from whichever spellbook is open (free, 30-minute cooldown). True once it moved the bot:
        the route planner can start from home when it can't from where the bot stands."""
        before = self.position
        self.log("Travel: no route from here, casting Home Teleport")
        for book in ("standard", "lunar", "zaros", "arceuus"):
            try:
                self.act({"type": "spell", "spell": f"magic_spellbook:teleport_home_{book}"})
            except GatewayError:
                continue
            for _ in range(25):
                self.wait_ticks(1)
                if self.position != before and not self.player.get("delayed"):
                    return True
        return False

    def interact_loc(self, loc, option=None):
        self.act({"type": "loc", "id": loc["id"], "x": loc["x"], "z": loc["z"], "op": _op(loc, option)})

    def interact_npc(self, npc, option=None):
        self.act({"type": "npc", "index": npc["index"], "op": _op(npc, option)})

    def attack(self, npc):
        self.interact_npc(npc, "Attack")

    def take(self, item):
        self.act({"type": "obj", "id": item["id"], "x": item["x"], "z": item["z"], "op": 3})

    def item_option(self, item, option):
        """Click an inventory item option (e.g. "Drop", "Eat", "Wield", "Bury")."""
        self.act({"type": "held", "slot": item["slot"], "op": _op(item, option)})

    def drop(self, item):
        self.item_option(item, "Drop")

    def drop_all(self, pattern):
        for item in self.inv_items(pattern):
            self.drop(item)
            self.wait_ticks(1)

    def use_on_loc(self, item, loc):
        self.act({"type": "use_on_loc", "slot": item["slot"], "id": loc["id"], "x": loc["x"], "z": loc["z"]})

    def use_on_obj(self, item, ground):
        """Use an inventory item on an item lying on the ground (a tinderbox on logs on the floor)."""
        self.act({"type": "use_on_obj", "slot": item["slot"], "id": ground["id"], "x": ground["x"], "z": ground["z"]})

    def use_on_npc(self, item, npc):
        self.act({"type": "use_on_npc", "slot": item["slot"], "index": npc["index"]})

    def use_on_item(self, item, target):
        self.act({"type": "use_on_item", "slot": item["slot"], "target": target["slot"]})

    def click(self, component, op=1, sub=-1, obj=-1):
        """Click an interface component by name, e.g. "bankmain:depositinv"."""
        self.act({"type": "button", "component": component, "op": op, "sub": sub, "obj": obj})

    def resume(self, component, sub=-1):
        """Resume a pause button, e.g. a room in the Room Creation Menu: resume("poh_add_room:kitchen", 3)."""
        self.act({"type": "resume", "component": component, "sub": sub})

    def special(self):
        """Toggle the special attack (the orb); the next attack uses it, instant specs fire now."""
        self.click("orbs:specbutton")

    def continue_dialog(self):
        self.act({"type": "continue"})

    def enter_count(self, value):
        """Answer an "Enter amount" box."""
        self.act({"type": "count", "value": int(value)})

    def pick_obj(self, item_id):
        """Answer an item search box (GE search, ::spawn) with an item id."""
        self.act({"type": "pick_obj", "id": int(item_id)})

    def choose(self, option, quantity=None):
        """Pick a dialog option by number (1-based) or by its text.

        On a Make-X chatbox (dialog interface "skillmulti", e.g. after knife on logs) the options
        are the products; quantity is how many to make (default: All, the dialog's "max").
        """
        if isinstance(option, str):
            dialog = self.dialog() or {}
            options = [o.lower() for o in dialog.get("options", [])]
            if option.lower() not in options:
                raise GatewayError(f"No dialog option '{option}' (have {dialog.get('options')})")
            option = options.index(option.lower()) + 1
        action = {"type": "choose", "option": option}
        if quantity is not None:
            action["quantity"] = int(quantity)
        self.act(action)

    def say(self, text):
        self.act({"type": "say", "text": text})

    def command(self, text):
        self.act({"type": "command", "text": text})

    def close_interface(self):
        self.act({"type": "close"})

    # --- banking -----------------------------------------------------------------------------

    def bank_open(self):
        return "bankmain" in self.state()["interfaces"]

    def open_bank(self, timeout=20):
        """Open the nearest bank booth or chest (walking there first)."""
        if self.bank_open():
            return True
        booth = self.find_loc(re.compile(r"bank", re.I), "Bank") or self.find_loc(None, "Bank")
        if booth:
            self.interact_loc(booth, "Bank")
        else:
            banker = self.find_npc(None, "Bank")
            if not banker:
                raise GatewayError("No bank booth or banker in view")
            self.interact_npc(banker, "Bank")
        return self.wait_until(self.bank_open, timeout)

    def close_bank(self, timeout=5):
        """Close the bank. The game closes the gaps in it then, so bank slots can change."""
        if self.bank_open():
            self.close_interface()
        return self.wait_until(lambda: not self.bank_open(), timeout)

    def deposit_inventory(self):
        self.click("bankmain:depositinv")
        self.wait_ticks(2)

    def deposit_equipment(self):
        """Deposit everything you're wearing."""
        self.click("bankmain:depositworn")
        self.wait_ticks(2)

    def deposit(self, item, amount="all"):
        """Deposit an inventory item (or the first one with that name) while the bank is open: 1, 5, 10, "all" or
        any other count."""
        if not isinstance(item, dict):
            item = next(iter(self.inv_items(item)), None)
            if item is None:
                raise GatewayError("That item isn't in the backpack")
        ops = {1: 3, 5: 4, 10: 5, "all": 8}
        if amount in ops:
            self.click("bankside:items", op=ops[amount], sub=item["slot"], obj=item["id"])
            return
        self.click("bankside:items", op=7, sub=item["slot"], obj=item["id"])   # Deposit-X
        self.enter_count(amount)
        self.wait_ticks(1)

    def deposit_all_except(self, *keep):
        """Deposit the whole backpack but the items matching any of `keep` (names or compiled regexes)."""
        matchers = [_matcher(k) for k in keep]
        seen = set()
        for item in self.inventory():
            if item["id"] not in seen and not any(m(item["name"]) for m in matchers):
                seen.add(item["id"])
                self.deposit(item, "all")
        self.wait_ticks(2)

    def withdraw(self, pattern, amount=1):
        """Withdraw from the open bank: 1, 5, 10, "all", or any other count with Withdraw-X (user-requested
        2026-11-16: simba took Dragon Slayer's 7,774 coins 10 at a time, ~15 minutes at the bank)."""
        item = pattern if isinstance(pattern, dict) else self.bank_item(pattern)
        if item is None:
            raise GatewayError(f"No {pattern} in the bank")
        ops = {1: 2, 5: 3, 10: 4, "all": 7}
        if amount not in ops:
            if amount >= item.get("count", 1):
                amount = "all"
            else:
                self.click("bankmain:items", op=6, sub=item["slot"], obj=item["id"])   # Withdraw-X
                self.enter_count(amount)
                self.wait_ticks(1)
                return
        self.click("bankmain:items", op=ops[amount], sub=item["slot"], obj=item["id"])
        self.wait_ticks(1)

    def withdraw_noted(self, pattern, amount="all"):
        """Withdraw as bank notes, then put the bank back to withdrawing items."""
        before = self.bank_info()["noted"]
        self.bank_set_noted(True)
        try:
            self.withdraw(pattern, amount)
        finally:
            if not before:
                self.bank_set_noted(False)

    def withdraw_all_but_one(self, pattern):
        """Withdraw all but one: one stays to keep the item's place."""
        self._bank_click(pattern, 8)

    def withdraw_placeholder(self, pattern):
        """Withdraw all and leave a placeholder in its slot."""
        self._bank_click(pattern, 9)

    def _bank_click(self, pattern, op):
        item = pattern if isinstance(pattern, dict) else self.bank_item(pattern)
        if item is None:
            raise GatewayError(f"No {pattern} in the bank")
        self.click("bankmain:items", op=op, sub=item["slot"], obj=item["id"])
        self.wait_ticks(1)

    # --- looking through the bank ------------------------------------------------------------
    # A bank item: {"slot", "id", "name", "count", "value" (one's value), "tradeable", "ops", "examine"}. Slots run through the
    # tabs in order: tab 1's items first, then tab 2's..., the main tab (tab 0) last.

    def bank_info(self):
        """{"tabs": [slots of tab 1..9], "capacity", "tab" (the one shown), "insert", "noted", "placeholders"}. The tabs are
        right while the bank is open."""
        info = self.state().get("bankInfo")
        if info is None:
            raise GatewayError("This server doesn't have the bank tools yet")
        return info

    def bank_items(self, pattern=None, tab=None, placeholders=False):
        """The bank's items, by name (or compiled regex) and tab (0 = main, 1-9). Placeholders only when asked for: they
        have "placeholder" set to the item's name, and that name is matched."""
        match = _matcher(pattern)
        slots = None if tab is None else self._tab_slots(tab)
        return [i for i in self.bank()
                if (placeholders or not i.get("placeholder")) and match(i.get("placeholder") or i["name"])
                and (slots is None or i["slot"] in slots)]

    def bank_item(self, pattern):
        """The first bank item with that name (or matching a compiled regex), or None."""
        return next(iter(self.bank_items(pattern)), None)

    def bank_count(self, pattern=None):
        """How many of an item the bank has (every stack that matches)."""
        return sum(i["count"] for i in self.bank_items(pattern))

    def bank_has(self, pattern, count=1):
        return self.bank_count(pattern) >= count

    def bank_value(self, tab=None):
        """What the bank (or one tab) is worth, at the items' values."""
        return sum(i["count"] * i.get("value", 0) for i in self.bank_items(tab=tab))

    def bank_free_slots(self):
        return max(0, self.bank_info()["capacity"] - len(self.bank()))

    def bank_full(self):
        return self.bank_free_slots() == 0

    def bank_tab_of(self, slot):
        """The tab (0 = main) a bank slot is in."""
        return next((tab for tab in range(1, 10) if slot in self._tab_slots(tab)), 0)

    def bank_tabs(self):
        """{tab: [its items]} for every tab with something in it, placeholders too."""
        tabs = {tab: self.bank_items(tab=tab, placeholders=True) for tab in range(10)}
        return {tab: items for tab, items in tabs.items() if items}

    def _tab_slots(self, tab):
        if tab not in range(10):
            raise GatewayError("Bank tabs are 0 (the main tab) to 9")
        sizes = self.bank_info()["tabs"]
        return range(sum(sizes), 1 << 30) if tab == 0 else range(sum(sizes[:tab - 1]), sum(sizes[:tab]))

    # --- organizing the bank -----------------------------------------------------------------
    # The bank must be open. The game makes at most 10 clicks a tick, so the *_moves / sort / organize functions send many
    # at once. A group shares its bank: a move whose slot holds something else by then is skipped by the server.

    def _need_bank(self):
        if not self.bank_open():
            raise GatewayError("Open the bank first (bot.open_bank())")

    def _bank_send(self, actions):
        """Send bank actions and wait until the game has made them all."""
        self._need_bank()
        for i in range(0, len(actions), 100):
            part = actions[i:i + 100]
            start = self.state()["tick"]
            self.act(*part)
            due = start + 2 + (len(part) + 9) // 10
            if not self.wait_until(lambda: self.state()["tick"] >= due, timeout=30 + 2 * TICK * len(part)):
                raise GatewayError("The server stopped answering while organizing the bank")

    def bank_move(self, source_slot, target_slot, insert=False):
        """Drag one bank slot onto another. They swap places; with insert=True the item goes in at the target and the
        others move up. Both slots must have an item. Returns whether it moved."""
        items = {i["slot"]: i for i in self.bank()}
        for slot in (source_slot, target_slot):
            if slot not in items:
                raise GatewayError(f"There's nothing in bank slot {slot}")
        if source_slot == target_slot:
            return True
        self.bank_moves([(source_slot, target_slot)], insert=insert)
        item = items[source_slot]["id"]
        # Inserting into a later tab puts it one slot lower: the slot it left closed up.
        near = {target_slot, target_slot - 1} if insert else {target_slot}
        return any(i["id"] == item and i["slot"] in near for i in self.bank())

    def bank_moves(self, moves, insert=False):
        """Many bank_move's at once, made in order: [(source_slot, target_slot), ...]. For swaps the slots are worked out as
        they'll be after the moves before; with insert=True they're not checked against what you saw."""
        self._need_bank()
        ids = {i["slot"]: i["id"] for i in self.bank()}
        before = self.bank_info()["insert"]
        actions = []
        for source, target in moves:
            action = {"type": "bank_move", "source": int(source), "target": int(target), "insert": bool(insert)}
            if source in ids and target in ids and (not insert or not actions):
                action["obj"], action["target_obj"] = ids[source], ids[target]
                if not insert:
                    ids[source], ids[target] = ids[target], ids[source]
            actions.append(action)
        if actions:
            self._bank_send(actions)
            if before != bool(insert):
                self.bank_set_insert(before)

    def bank_move_to_tab(self, items, tab):
        """Put an item (a bank item, a name or a compiled regex: all that match) or a list of them at the end of a tab.
        Tab 0 is the main tab; the first unused number makes a new tab. Returns how many are there now."""
        if isinstance(items, (dict, str, re.Pattern)):
            items = [items]
        found = []
        for item in items:
            found += [item] if isinstance(item, dict) else self.bank_items(item)
        there = {i["id"] for i in self.bank_items(tab=tab, placeholders=True)}
        self._bank_send([{"type": "bank_to_tab", "obj": i["id"], "source": i["slot"], "tab": tab}
                         for i in found if i["id"] not in there])
        there = {i["id"] for i in self.bank_items(tab=tab, placeholders=True)}
        return sum(i["id"] in there for i in found)

    def bank_new_tab(self, items):
        """Make a new tab of these items (see bank_move_to_tab). Returns its number."""
        tab = sum(size > 0 for size in self.bank_info()["tabs"]) + 1
        if tab > 9:
            raise GatewayError("All 9 bank tabs are in use")
        if not self.bank_move_to_tab(items, tab):
            raise GatewayError("None of those items are in the bank")
        return tab

    def bank_move_tab(self, tab, target_tab):
        """Move a whole tab (1-9) to another tab's place."""
        self._bank_send([{"type": "bank_move_tab", "source": tab, "target": target_tab}])

    def bank_collapse_tab(self, tab):
        """Take a tab (1-9) away: its items go to the main tab and the later tabs move up."""
        if tab not in range(1, 10):
            raise GatewayError("Only tabs 1-9 can be collapsed")
        self._bank_send([{"type": "button", "component": "bankmain:tabs", "op": 6, "sub": 10 + tab, "obj": -1}])

    def bank_show_tab(self, tab):
        """Show a tab (0 = the main tab, everything)."""
        self._bank_send([{"type": "button", "component": "bankmain:tabs", "op": 1, "sub": 10 + tab, "obj": -1}])

    def bank_set_insert(self, on):
        """Dragging inserts (True) or swaps (False). bank_move picks the right one itself."""
        self._bank_send([{"type": "button", "component": "bankmain:insert" if on else "bankmain:swap", "op": 1}])

    def bank_set_noted(self, on):
        """Withdraw as notes (True) or as items (False)."""
        self._bank_send([{"type": "button", "component": "bankmain:note" if on else "bankmain:item", "op": 1}])

    def bank_set_placeholders(self, on):
        """Always leave a placeholder when the last of an item is withdrawn."""
        if self.bank_info()["placeholders"] != bool(on):
            self._bank_send([{"type": "button", "component": "bankmain:placeholder", "op": 1}])

    def bank_release_placeholders(self, pattern=None, tab=None):
        """Remove placeholders: all of them, those with a name, or a tab's. Returns how many."""
        found = [i for i in self.bank_items(pattern, tab=tab, placeholders=True) if i.get("placeholder")]
        if found:
            self._bank_send([{"type": "button", "component": "bankmain:items", "op": 1, "sub": i["slot"], "obj": i["id"]}
                             for i in reversed(found)])
        return len(found)

    BANK_SORTS = {
        "name": lambda i: (i.get("placeholder") or i["name"] or "").lower(),
        "value": lambda i: -i.get("value", 0),
        "stack_value": lambda i: -i.get("value", 0) * i["count"],
        "count": lambda i: -i["count"],
        "id": lambda i: i["id"],
    }

    def _bank_key(self, by):
        if callable(by):
            return by
        if by not in self.BANK_SORTS:
            raise GatewayError(f"Sort the bank by {', '.join(self.BANK_SORTS)} or a function")
        return self.BANK_SORTS[by]

    def bank_sort(self, by="name", tab=None, reverse=False):
        """Sort a tab (0 = main), or every tab within itself. `by`: "name", "value" (dearest first), "stack_value", "count",
        "id", or your own function of a bank item. Returns True when it's in order."""
        self._need_bank()
        key = self._bank_key(by)
        for _ in range(4):    # again only if a groupmate changed the bank meanwhile
            moves = []
            for t in (range(10) if tab is None else [tab]):
                now = self.bank_items(tab=t, placeholders=True)
                moves += _swaps([i["slot"] for i in now], now, sorted(now, key=key, reverse=reverse))
            if not moves:
                return True
            self.bank_moves(moves)
        return False

    def bank_organize(self, groups, sort="name"):
        """Sort the whole bank into tabs: groups[0] becomes tab 1, groups[1] tab 2... (9 at most), the rest the main tab.

            bot.bank_organize([
                ["Coins", re.compile("rune$")],                 # names and regexes
                re.compile("lobster|shark|swordfish", re.I),    # one of them is fine too
                lambda item: item["value"] > 10000,             # or your own function of the bank item
            ], sort="value")

        An item goes to the first group that wants it; a group with nothing in the bank is left out. `sort` as in bank_sort,
        None to leave the order. The tabs there were are taken apart when they differ. Returns {tab: how many items}."""
        if len(groups) > 9:
            raise GatewayError("The bank has 9 tabs at most")
        self._need_bank()
        tests = [_bank_group(g) for g in groups]
        plan = [[] for _ in tests]
        for item in self.bank_items(placeholders=True):
            place = next((n for n, wants in enumerate(tests) if wants(item)), None)
            if place is not None:
                plan[place].append(item)
        plan = [items for items in plan if items]
        now = [{i["id"] for i in self.bank_items(tab=t, placeholders=True)} for t in range(1, 10)]
        if now != [{i["id"] for i in items} for items in plan] + [set()] * (9 - len(plan)):
            for tab in range(9, 0, -1):
                if self.bank_info()["tabs"][tab - 1]:
                    self.bank_collapse_tab(tab)
            for tab, items in enumerate(plan, 1):
                self.bank_move_to_tab(items, tab)
        if sort is not None:
            self.bank_sort(sort)
        return {tab: len(items) for tab, items in self.bank_tabs().items()}

    # --- slayer ------------------------------------------------------------------------------

    def quests(self):
        """Bot Scape's quests: [{name, state, done_value, status ('not_started'/'started'/'done'),
        quest_points}]. The state is the quest's own var, the same one the quest list reads."""
        return (self.state().get("quests") or {}).get("list", [])

    def quest(self, name):
        """One quest's entry by (case-insensitive) name, or None."""
        name = name.lower()
        return next((q for q in self.quests() if q["name"].lower() == name), None)

    def quest_points(self):
        return (self.state().get("quests") or {}).get("points", 0)

    def slayer(self):
        """{"task": "hill giants" or None, "remaining", "monsters": [npc ids], "area", "master",
        "points", "streak"}."""
        return self.state().get("slayer") or {}

    def get_slayer_task(self, master="Turael", timeout=60):
        """Go to a Slayer master (see SLAYER_MASTERS) and ask for an assignment. Returns the task
        dict (see slayer()), or None when the master refused (combat level, Slayer level...)."""
        x, z, level, name = SLAYER_MASTERS[master]
        if not self.travel(x, z, level=level, tolerance=4):
            raise GatewayError(f"Couldn't get to {master}")
        npc = self.find_npc(name, "Assignment")
        if npc is None:
            raise GatewayError(f"{name} isn't here")
        self.interact_npc(npc, "Assignment")
        # Walk up to them and wait for them to answer.
        if not self.wait_until(lambda: self.dialog() is not None, timeout=20):
            return None
        end = time.time() + timeout
        while time.time() < end and self.dialog():
            self.continue_dialog()
            self.wait_ticks(2)
        task = self.slayer()
        return task if task.get("task") else None

    def task_spots(self):
        """Where the task's monsters are in the world, nearest first:
        [{"x", "z", "level", "count", "name", "distance"}] (another floor counts as far)."""
        ids = self.slayer().get("monsters") or []
        if not ids:
            return []
        x, z, level = self.position
        return request("GET", f"/world/npcs?ids={','.join(map(str, ids))}&x={x}&z={z}&level={level}")

    def best_slayer_master(self):
        """The highest Slayer master this bot can use (combat level and Slayer level)."""
        combat = self.player.get("combatLevel") or 3
        slayer = self.level("slayer")
        # The quest that lets you reach each master (problems log 2026-11-09: Slayer walked to Mazchna in Canifis
        # and the Paterdomus barrier turned it back: "You need to complete Priest in Peril to pass").
        reach = {"Mazchna": "Priest in Peril", "Chaeldar": "Lost City", "Duradel": "Shilo Village"}
        for name, need_combat, need_slayer in (("Duradel", 100, 50), ("Nieve", 85, 1), ("Chaeldar", 70, 1),
                                               ("Vannaka", 40, 1), ("Mazchna", 20, 1)):
            quest = self.quest(reach[name]) if name in reach else None
            if name in reach and (quest or {}).get("status") != "done":
                continue
            if combat >= need_combat and slayer >= need_slayer:
                return name
        return "Spria"

    def is_task_monster(self, npc):
        """Is this npc (from find_npcs) on the bot's Slayer task?"""
        return npc.get("id") in (self.slayer().get("monsters") or [])

    # --- prayer ------------------------------------------------------------------------------

    def prayers(self):
        """{"points": prayer points left, "active": ["Protect from Magic", ...]}."""
        return self.state().get("prayer") or {"points": 0, "active": []}

    def pray(self, name, on=True):
        """Turn a prayer on (or off with on=False), e.g. bot.pray("Protect from Magic"). The server
        clicks that prayer's button; turning on a protection prayer turns the other one off."""
        self.act({"type": "prayer", "name": name, "on": on})
        self.wait_ticks(1)

    def pray_against(self, enemy=None):
        """Turn on the protection prayer against a monster's attacks: one from bot.attackers(), or leave it out for everything
        attacking the bot. The prayer's name, or None (nothing to pray against, no prayer points, Prayer level too low).

        Call it every tick of a fight: while bot.attackers(): bot.pray_against(); bot.wait_ticks(1). It clicks only when
        another prayer is needed.

        A monster with one style: that one. One with more: the last attack it was seen making (enemy["attackStyle"], with
        enemy["attackAge"] ticks since), so Jad's is prayed when he rears up. Nobody can know an attack that hasn't started.
        Several monsters: the one whose attack comes first (enemy["attackIn"], ticks until it can attack again: 0 is the
        coming tick, None is not known), the strongest when they come together.
        enemy["styles"] has every style its kind can use. Some special attacks go through prayer: move away from those."""
        state = self.state()
        if enemy is None:
            indexes = (state.get("activity") or {}).get("attackers")
            foes = [n for n in state["npcs"] if (n["index"] in indexes if indexes is not None else n.get("fightingMe"))]
        else:
            foes = [n for n in state["npcs"] if n["index"] == enemy["index"]] or [enemy]
        prayer = state.get("prayer") or {"points": 0, "active": []}
        level = state["stats"].get("prayer", {}).get("base", 1)
        on = next((s for s, (name, _) in PROTECTION.items() if name in prayer["active"]), None)
        shield = any("ragonfire" in (i["name"] or "") or "nti-dragon" in (i["name"] or "") for i in state.get("equipment") or [])
        # Only those about to attack, or whose hit may still be on its way (Jad's is decided 3 ticks after he starts).
        soon = [n for n in foes if (n.get("attackIn") or 0) <= 1 or (n.get("attackAge") if n.get("attackAge") is not None else 99) <= 3]
        danger = {}
        for foe in soon or foes:
            style = _style_of(foe, on, shield)
            if style and level >= PROTECTION[style][1]:
                danger[style] = danger.get(style, 0) + max(1, foe.get("combatLevel") or 1)
        if not danger or prayer["points"] <= 0:
            return None
        # Several at once: the style with the strongest monsters behind it, and no switching when it's a tie.
        style = max(danger, key=lambda s: (danger[s], s == on))
        name = PROTECTION[style][0]
        if style != on:
            self.pray(name)
        return name

    def attack_style(self, enemy=None):
        """How a monster attacks: "magic", "ranged" or "melee", the last one it was seen using. None when not known yet.
        Leave the monster out for the nearest one attacking the bot.

        if bot.attack_style() == "magic": bot.pray("Protect from Magic")
        A monster with one style: that one. bot.pray_against() does the whole job in one line."""
        foe = self._foe(enemy)
        styles = (foe or {}).get("styles") or []
        return (foe or {}).get("attackStyle") or (styles[0] if len(styles) == 1 else None)

    def next_attack(self, enemy=None):
        """Ticks until a monster can attack again: 0 is the coming tick. None when not known (some bosses keep their own time).
        Leave the monster out for the nearest one attacking the bot.

        if bot.next_attack() == 0: bot.pray_against()
        It's when it can attack, not that it will: it may be too far away."""
        return (self._foe(enemy) or {}).get("attackIn")

    def _foe(self, enemy=None):
        """A monster as it is now: the one given (None when it's gone), or the nearest one attacking the bot."""
        if enemy is None:
            return next(iter(self.attackers()), None)
        return next((n for n in self.state()["npcs"] if n["index"] == enemy["index"]), None)

    def prayers_off(self):
        for name in list(self.prayers().get("active", [])):
            self.pray(name, on=False)

    # --- grand exchange ----------------------------------------------------------------------

    def go_to_ge(self):
        """Travel to the Grand Exchange (offers can only be made there)."""
        return self.travel(3164, 3485, tolerance=4)

    def ge_offers(self):
        """[{"slot", "type": "buy"/"sell", "item", "id", "price", "completed", "total", "finished",
        "aborted", "collectItems", "collectCoins"}]."""
        return self.state().get("ge") or []

    def ge_buy(self, item, quantity=1, price=None):
        """Offer to buy (item name or id). Price defaults to the guide price; coins are taken now."""
        action = {"type": "ge_buy", "item": item, "quantity": quantity}
        if price is not None:
            action["price"] = price
        self.act(action)
        self.wait_ticks(2)

    def ge_sell(self, item, quantity=None, price=None):
        """Offer to sell (item name or id; noted or not). Quantity defaults to everything carried."""
        action = {"type": "ge_sell", "item": item}
        if quantity is not None:
            action["quantity"] = quantity
        if price is not None:
            action["price"] = price
        self.act(action)
        self.wait_ticks(2)

    def ge_history(self):
        """The last 20 finished trades: [{"type": "buy"/"sell", "item", "id", "count", "price" (each), "time"}]."""
        return self.state().get("geHistory") or []

    def ge_modify(self, slot, quantity=None, price=None):
        """Change an active offer's quantity and/or price, keeping what it already traded."""
        action = {"type": "ge_modify", "slot": slot}
        if quantity is not None:
            action["quantity"] = quantity
        if price is not None:
            action["price"] = price
        self.act(action)
        self.wait_ticks(2)

    def ge_set(self, name):
        """Swap an item set (e.g. "Rune armour set (lg)") for its pieces, or the pieces for the set."""
        self.act({"type": "ge_set", "set": name})
        self.wait_ticks(2)

    def ge_abort(self, slot):
        self.act({"type": "ge_abort", "slot": slot})
        self.wait_ticks(2)

    def ge_collect(self, bank=False):
        """Collect every finished item and coin (to the bank with bank=True)."""
        self.act({"type": "ge_collect", "bank": bank})
        self.wait_ticks(2)

    # --- shops -------------------------------------------------------------------------------

    def shop(self):
        """The open shop, or None: {"title", "stock": [{slot, name, count, price}], "sell": [...]}."""
        return self.state().get("shop")

    def open_shop(self, keeper=None, timeout=20):
        """Talk-trade with the nearest shopkeeper (an NPC with a "Trade" option) and wait for the shop."""
        if self.shop():
            return True
        npc = self.find_npc(keeper, "Trade") if keeper else self.find_npc(None, "Trade")
        if npc is None:
            raise GatewayError(f"No shopkeeper{' ' + keeper if keeper else ''} with a Trade option in view")
        self.interact_npc(npc, "Trade")
        return self.wait_until(lambda: self.shop() is not None, timeout)

    def buy(self, pattern, amount=1):
        """Buy from the open shop. Any amount: sent as 50s, 10s, 5s and 1s."""
        match = _matcher(pattern)
        shop = self.shop() or {}
        item = next((i for i in shop.get("stock", []) if match(i["name"])), None)
        if item is None:
            raise GatewayError(f"The shop has no {pattern}")
        for size in (50, 10, 5, 1):
            while amount >= size:
                self.act({"type": "shop_buy", "slot": item["slot"], "amount": size})
                amount -= size
                self.wait_ticks(1)

    def sell(self, pattern, amount=1):
        """Sell inventory items to the open shop (any amount, sent as 50s, 10s, 5s and 1s)."""
        match = _matcher(pattern)
        for size in (50, 10, 5, 1):
            while amount >= size:
                item = next((i for i in self.inventory() if match(i["name"])), None)
                if item is None:
                    return
                self.act({"type": "shop_sell", "slot": item["slot"], "amount": size})
                amount -= size
                self.wait_ticks(1)

    # --- magic -------------------------------------------------------------------------------

    @staticmethod
    def _spell(name):
        """"Wind Strike" or "wind_strike" -> the spellbook component "magic_spellbook:wind_strike"."""
        return name if ":" in name else "magic_spellbook:" + name.strip().lower().replace(" ", "_")

    def cast_on_npc(self, spell, npc):
        self.act({"type": "spell_on_npc", "spell": self._spell(spell), "index": npc["index"]})

    def cast_on_player(self, spell, player):
        """A spell on another player from state()["players"] (e.g. Tele Block)."""
        self.act({"type": "spell_on_player", "spell": self._spell(spell), "index": player["index"]})

    def cast_on_item(self, spell, item):
        self.act({"type": "spell_on_item", "spell": self._spell(spell), "slot": item["slot"]})

    def emote(self, name):
        """Perform an emote from the emote tab by name, e.g. "Jump for Joy"."""
        self.act({"type": "emote", "name": name})

    def cast(self, spell):
        """A spell without a target, e.g. "Varrock Teleport"."""
        self.act({"type": "spell", "spell": self._spell(spell)})

    # --- what the character is doing ---------------------------------------------------------

    def activity(self):
        """What the character is doing now: {"doing", "target", "attackers", "anim", "animAge", "skill", "xpAge", "hurtAge",
        "style", "autoRetaliate"}. The ages are in game ticks (0.6 s) and None when it hasn't happened yet."""
        state = self.state()
        if state.get("activity"):
            return state["activity"]
        p = state["player"]      # a server from before 2026-12-23
        doing = ("walking" if p.get("moving") or p.get("hasRoute") else "talking" if state.get("dialog")
                 else "working" if p.get("busy") or p.get("interacting") else "idle")
        return {"doing": doing, "target": None, "attackers": [n["index"] for n in state["npcs"] if n.get("fightingMe")], "anim": None,
                "animAge": None, "skill": None, "xpAge": None, "hurtAge": None, "style": None, "autoRetaliate": None}

    def doing(self):
        """One word: "idle", "walking", "working" (mining, smelting, cooking...), "fighting", "talking" or "dead"."""
        return self.activity()["doing"]

    def is_doing(self, *what):
        """bot.is_doing("working", "walking")"""
        return self.doing() in what

    def animation(self):
        """The id of the animation it plays now, or None when it's still."""
        a = self.activity()
        return a["anim"] if a["animAge"] is not None and a["animAge"] <= 5 else None

    def wait_until_done(self, timeout=180, quiet=2):
        """Wait until it stops what it's doing: idle for `quiet` ticks in a row, or a chat window opens. False: timeout."""
        still, end = 0, time.time() + timeout
        while time.time() < end:
            doing = self.doing()
            if doing in ("talking", "dead"):
                return True
            still = still + 1 if doing == "idle" else 0
            if still > quiet:
                return True
            self.wait_ticks(1)
        return False

    def wait_until_started(self, timeout=15):
        """Wait until it does something (after a click). False: nothing happened."""
        return self.wait_until(lambda: self.doing() != "idle", timeout)

    def under_attack(self):
        """Whether a monster is attacking it."""
        return bool(self.activity()["attackers"])

    def attackers(self):
        """The monsters attacking it, nearest first.

        Each one has "name", "index", "hp", and how it fights: "styles" (all it can use), "attackStyle" (the last one seen),
        "attackAge" (ticks since) and "attackIn" (ticks until it can attack again)."""
        state = self.state()
        indexes = (state.get("activity") or {}).get("attackers")
        return [n for n in state["npcs"] if (n["index"] in indexes if indexes is not None else n.get("fightingMe"))]

    def hp(self):
        return self.stats()["hitpoints"]["level"]

    def hp_percent(self):
        hp = self.stats()["hitpoints"]
        return 100 * hp["level"] // max(1, hp["base"])

    # --- finding places ----------------------------------------------------------------------

    def places(self, what, limit=5, option=None, near=None, wilderness=False, avoid=(), with_bank=False):
        """Where something is, anywhere in the world, nearest first by the real walk of this character: what it can't get to
        (a quest, a level, a key) is left out.

            bot.places("furnace")                       # also: anvil, range, bank, altar, spinning wheel, loom, water...
            bot.places("Iron rocks", limit=10)          # any object or npc by its name
            bot.places("furnace", with_bank=True)       # the shortest walk together with a bank
            bot.places("Cow", near="Falador", avoid=["Lumbridge"])

        A place: {"name", "town", "x", "z", "level", "stand" (the tile to stand on), "steps" (the walk), "ops", "wilderness",
        "monsters" (strong ones near it), "bank"}. The Wilderness is left out unless wilderness=True."""
        names, options, kind = PLACES.get(str(what).lower(), ((what,) if isinstance(what, str) else tuple(what), (), None))
        query = {"limit": 20 if avoid or with_bank else max(1, min(20, limit))}
        if names:
            query["name"] = "|".join(names)
        if option or options:
            query["option"] = option or "|".join(options)
        if kind:
            query["kind"] = kind
        if near is not None:
            query["from"] = ",".join(str(int(n)) for n in _spot(near))
        if wilderness:
            query["wilderness"] = 1
        if with_bank:
            query["bank"] = 1
            query["limit"] = 8
        answer = request("GET", f"/bots/{_q(self.name)}/places?" + urllib.parse.urlencode(query), timeout=40)
        self._blocked, self._places_seen = answer.get("blocked") or [], answer.get("found") or 0
        away = [_spot(a) for a in ([avoid] if isinstance(avoid, (str, dict)) or _is_spot(avoid) else avoid)]
        found = [p for p in answer["places"] if not any(max(abs(p["x"] - a[0]), abs(p["z"] - a[1])) <= NEAR_TOWN for a in away)]
        for p in found:
            p["town"] = _town(p["x"], p["z"])
        if with_bank:
            found.sort(key=lambda p: p["steps"] + 2 * (p.get("bank") or {"steps": 10_000})["steps"])
        return found[:limit]

    def place(self, what, **how):
        """The best place for something (see places), or a CantDo error that says why there's none."""
        found = self.places(what, limit=1, **how)
        if found:
            return found[0]
        why = f" It needs: {'; '.join(self._blocked[:4])}." if self._blocked and self._places_seen else ""
        raise CantDo(f"No {what if isinstance(what, str) else ' or '.join(what)} "
                     + ("I can walk to." if self._places_seen else "on the map (is the name right?).") + why)

    def go_to(self, where, tolerance=1):
        """Go somewhere: a town ("Varrock"), a kind of place ("furnace", "bank"), an object's or npc's name, (x, z[, level]),
        or a place from places(). Returns the place or tile it went to; a CantDo error when there's no way."""
        if isinstance(where, str) and where.lower() not in TOWNS:
            where = self.place(where)
        if isinstance(where, dict) and "stand" in where:
            x, z, level = where["stand"]
            if where.get("monsters"):
                self.log(f"Careful: {', '.join(where['monsters'])} near the {where['name']}")
            close = 0
        else:
            x, z, level = _spot(where)
            close = 4 if isinstance(where, str) else tolerance
        px, pz, plevel = self.position
        if plevel == level and max(abs(px - x), abs(pz - z)) <= close:
            return where
        if not self.travel(x, z, level=level, tolerance=close) and not self.travel(x, z, level=level, tolerance=max(2, close)):
            trip = self.state().get("travel") or {}
            raise CantDo(f"Couldn't get to {where['name'] if isinstance(where, dict) else where}: {trip.get('message') or 'no way there'}")
        return where

    def _in_view(self, names, option, distance=15, skip=(), suits=None):
        """The nearest object or npc in view called one of `names` with `option`, near enough to click."""
        wanted = {n.lower() for n in names}
        state = self.state()
        level = state["player"]["level"]
        found = [e for e in state["locs"] + state["npcs"]
                 if (not wanted or (e.get("name") or "").lower() in wanted) and (option is None or _op_index(e.get("ops"), option))
                 and e.get("distance", 0) <= distance and e.get("level", level) == level and (e["x"], e["z"]) not in skip
                 and (suits is None or suits([o for o in e.get("ops") or [] if o]))]
        return min(found, key=lambda e: e.get("distance", 0)) if found else None

    def _click(self, entity, option=None):
        (self.interact_npc if "index" in entity else self.interact_loc)(entity, option)

    def _walk_up(self, kind, at, avoid, wilderness=False, with_bank=True):
        """At a station (furnace, anvil...): the object to click. Stays at one it already stands by, unless told where."""
        names, options, _ = PLACES[kind]
        option = options[0] if options else None
        avoid = ([avoid] if isinstance(avoid, (str, dict)) or _is_spot(avoid) else list(avoid))
        here = self._in_view(names, option, 3, self._shut)
        if at is None and here:
            return here
        if isinstance(at, dict):
            place = at
        elif at is not None:
            found = self.places(kind, 20, near=at, avoid=avoid, wilderness=wilderness)
            place = next((p for p in found if (p["x"], p["z"]) not in self._shut), None) or self.place(kind, near=at, avoid=avoid)
        else:
            found = self.places(kind, 20, avoid=avoid, wilderness=wilderness, with_bank=with_bank)
            place = next((p for p in found if (p["x"], p["z"]) not in self._shut), None) or self.place(kind, avoid=avoid)
        self.go_to(place)
        there = self._in_view(names, option, 6, self._shut)
        if there is None:
            raise CantDo(f"The {place['name']} at {place['x']}, {place['z']} isn't there")
        return there

    # --- eating, drinking and gear -----------------------------------------------------------

    def food(self):
        """The food in the backpack."""
        return [i for i in self.inventory() if not i.get("noted") and _op_index(i.get("ops"), "Eat")]

    def eat(self, what=None):
        """Eat something from the backpack (the first food, or the one named). False when there's none."""
        match = _matcher(what)
        food = next((i for i in self.food() if match(i["name"])), None)
        if food is None:
            return False
        return self._swallow(food, "Eat")

    def _swallow(self, item, option):
        """Eat or drink and see it gone. The game takes the next bite only some ticks after the last one: clicked again."""
        def carried():
            return sorted((i["slot"], i["id"], i["count"]) for i in self.inventory())
        before = carried()
        for _ in range(4):
            self.item_option(item, option)
            if self.wait_until(lambda: carried() != before, timeout=1.5):
                return True
        return False

    def eat_below(self, percent=50, what=None):
        """Eat when hitpoints are under `percent` %. True when it ate."""
        return self.hp_percent() < percent and self.eat(what)

    def drink(self, potion):
        """Drink a dose: bot.drink("Prayer potion"), from the one with the fewest doses. False when there's none."""
        wanted = potion.lower()
        found = [i for i in self.inventory() if not i.get("noted") and _op_index(i.get("ops"), "Drink")
                 and (i["name"].lower() == wanted or re.sub(r"\s*\(\d\)$", "", i["name"].lower()) == wanted)]
        if not found:
            return False
        return self._swallow(min(found, key=lambda i: i["name"]), "Drink")

    def worn(self, pattern=None):
        """What it wears (all of it, or the items matching)."""
        match = _matcher(pattern)
        return [i for i in self.state()["equipment"] if match(i["name"])]

    def is_wearing(self, pattern):
        return bool(self.worn(pattern))

    def equip(self, *names):
        """Put on items from the backpack; what's worn already is fine. A CantDo error when one isn't there or won't go on."""
        for name in names:
            if self.is_wearing(name):
                continue
            item = next((i for i in self.inv_items(name) if not i.get("noted")), None)
            if item is None:
                raise CantDo(f"No {_text(name)} in the backpack to put on")
            option = next((o for o in ("Wear", "Wield", "Equip") if _op_index(item.get("ops"), o)), None)
            if option is None:
                raise CantDo(f"{item['name']} can't be worn")
            self.new_messages()
            self.item_option(item, option)
            if not self.wait_until(lambda: any(i["id"] == item["id"] for i in self.worn()), timeout=4):
                raise CantDo(f"Couldn't put on {item['name']}{self._said()}")
        return True

    def unequip(self, *names):
        """Take off worn items (into the backpack)."""
        for name in names:
            for item in self.worn(name):
                self.click(f"wornitems:slot{item['slot']}")
                self.wait_until(lambda: all(i["slot"] != item["slot"] for i in self.worn()), timeout=4)

    def save_loadout(self, name):
        """Remember what it wears now as `name` (kept in a file by the script). Put it on again with wear_loadout(name)."""
        saved = _loadouts()
        saved.setdefault(self.name, {})[name] = [i["name"] for i in self.worn()]
        _loadouts(saved)
        return saved[self.name][name]

    def wear_loadout(self, name):
        """Put on a saved loadout, or a list of item names. What isn't in the backpack comes from the bank when it's open.
        Returns the names it couldn't find."""
        wanted = _loadouts().get(self.name, {}).get(name) if isinstance(name, str) else list(name)
        if wanted is None:
            raise CantDo(f"No loadout called {name}: save one first with bot.save_loadout(\"{name}\")")
        missing = []
        for item in wanted:
            if not self.is_wearing(item) and not self.inv_items(item) and self.bank_open() and self.bank_has(item):
                self.withdraw(item, 1)
                self.wait_until(lambda: self.inv_items(item), timeout=4)
        if self.bank_open():
            self.close_bank()
        for item in wanted:
            if self.is_wearing(item) or self.inv_items(item):
                self.equip(item)
            else:
                missing.append(item)
        return missing

    # --- bank trips --------------------------------------------------------------------------

    def go_to_bank(self, avoid=(), wilderness=False):
        """Walk to the nearest bank this character can use and open it."""
        if self.bank_open():
            return True
        last = None
        if self._in_view((), "Bank", 6):
            try:
                if self.open_bank(8):
                    return True
            except GatewayError as e:
                last = e
        for place in self.places("bank", 3, avoid=avoid, wilderness=wilderness):
            try:
                self.go_to(place)
                if self.open_bank():
                    return True
            except GatewayError as e:      # shut for this character: the next one
                last = e
            self.log(f"Couldn't use the bank at {place['town'] or (place['x'], place['z'])}: trying the next one")
        raise CantDo(f"Couldn't open a bank{f' ({last})' if last else ''}")

    def bank_trip(self, keep=(), take=None, come_back=True):
        """The whole trip: to the nearest bank, everything in but `keep`, `take` out, and back to where it was.

            bot.bank_trip(keep=[re.compile("pickaxe")], take={"Lobster": 10})

        `take` is how many to have after it (what's kept counts), or "all". Returns what the bank was short of:
        {} when it got everything."""
        start = self.position
        keep = [keep] if isinstance(keep, (str, re.Pattern)) else list(keep)
        take = {n: 1 for n in take} if isinstance(take, (list, tuple, set)) else dict(take or {})
        self.go_to_bank()
        self.deposit_all_except(*keep, *take)
        missing = {}
        for name, wanted in take.items():
            have = self.inv_count(name)
            if wanted != "all" and have >= wanted:
                continue
            in_bank = self.bank_count(name)
            if in_bank:
                self.withdraw(name, "all" if wanted == "all" else min(wanted - have, in_bank))
                self.wait_until(lambda: self.inv_count(name) > have, timeout=4)
            if wanted == "all":
                if not self.inv_count(name):
                    missing[name] = 1
            elif self.inv_count(name) < wanted:
                missing[name] = wanted - self.inv_count(name)
        self.close_bank()
        if come_back:
            self.travel(start[0], start[1], level=start[2], tolerance=2)
        return missing

    # --- gathering and making ----------------------------------------------------------------

    def gather(self, what, amount=None, option=None, at=None, avoid=(), wilderness=False, when_full="stop", keep=None,
               stop_when=None, eat_at=40):
        """Mine, chop or fish: finds the nearest place, works there and goes on to the next rock or tree.

            bot.gather("Iron ore", 28)                       # an ore, logs or a raw fish
            bot.gather("Oak logs", when_full="bank")         # until you stop it: banks the logs and comes back
            bot.gather("Raw lobster", at="Catherby", when_full="drop")
            bot.gather("Dead tree", option="Chop down", amount=10)   # anything else: its name and what to click

        `amount`: how many to get in all; without it, until the backpack is full ("stop") or for good ("bank", "drop").
        `keep`: what a bank trip keeps (your tools and bait stay anyway). `stop_when`: a function; stops when it's true.
        Returns how many it got. A CantDo error says why it can't (no pickaxe, level too low, no way there)."""
        product = what if str(what).lower() in GATHER else None
        names, option, suits = GATHER[product.lower()] if product else ((what,), option, None)
        if option is None:
            raise CantDo(f"What do I click on {what}? Say option=\"Mine\", \"Chop down\"... Known by name: {', '.join(sorted(GATHER))}")
        if when_full not in ("stop", "bank", "drop"):
            raise ValueError('when_full is "stop", "bank" or "drop"')
        keep = [keep] if isinstance(keep, (str, re.Pattern)) else list(keep or ())
        got, bad, start, place = 0, {}, collections.Counter(i["name"] for i in self.inventory()), None
        idle, spots = 0, []

        def carried():
            if product:
                return self.inv_count(product)
            now = collections.Counter(i["name"] for i in self.inventory())
            return sum((now - start).values())

        def mine(name):
            """An item it gathered (not one it came with)."""
            return name not in start or (product is not None and name.lower() == product.lower())

        while (amount is None or got < amount) and not (stop_when and stop_when()):
            self._mind_yourself(eat_at)
            if self.inv_full():
                if when_full == "stop":
                    break
                if when_full == "bank":
                    self.bank_trip(keep=keep + [n for n in start if not mine(n)])
                else:
                    before = len(self.inventory())
                    for item in self.inventory():
                        if mine(item["name"]):
                            self.drop(item)
                            self.wait_ticks(1)
                    if len(self.inventory()) == before:
                        raise CantDo("The backpack is full and there's nothing I gathered in it to drop")
                continue
            now = time.time()
            target = self._in_view(names, option, 15, {s for s, until in bad.items() if until > now}, suits)
            if place is None or target is None:
                if place is not None and idle < 8:       # all mined out: they come back
                    idle += 1
                    self.wait_ticks(3)
                    continue
                if not spots:
                    spots = [s for s in self.places(names, 20, option=option, near=at, avoid=avoid, wilderness=wilderness)
                             if suits is None or suits(s["ops"])][:5]
                    if not spots:
                        self.place(names, option=option, near=at, avoid=avoid, wilderness=wilderness)    # says why
                        raise CantDo(f"No place for {what} I can walk to")
                place, idle = spots.pop(0), 0
                if place["level"] != self.position[2] or target is None or at is not None:
                    self.go_to(place)
                continue
            idle, before = 0, carried()
            self.new_messages()
            self._click(target, option)
            self.wait_until_started(4)
            self.wait_until(lambda: carried() > before or self.doing() in ("idle", "talking", "dead") or self.inv_full()
                            or self.hp_percent() < eat_at, timeout=60)
            said = self.new_messages()
            trouble = next((m for m in said if _NEEDS.search(m)), None)
            if trouble:
                raise CantDo(f"Can't get {what}: {trouble}")
            if carried() > before:
                # Fishing and big trees go on by themselves: stay with it.
                last = carried()
                while self.doing() == "working" and not self.inv_full() and (amount is None or got + carried() - before < amount) \
                        and self.hp_percent() >= eat_at and not (stop_when and stop_when()):
                    self.wait_ticks(1)
                    if self.activity()["animAge"] is None and carried() == last:
                        break
                    last = carried()
                got += carried() - before
            elif any("can't reach" in m.lower() for m in said) or self.doing() == "idle":
                bad[(target["x"], target["z"])] = time.time() + (60 if any("can't reach" in m.lower() for m in said) else 3)
            if self.dialog():
                self.continue_dialog()
                self.wait_ticks(1)
        return got

    def make(self, product, amount=None, using=None, at=None, avoid=(), wilderness=False):
        """Make something from what's in the backpack: at the best furnace, anvil..., or from two items.

            bot.make("Iron bar")                                  # the furnace with the shortest walk, bank included
            bot.make("Iron bar", at="Edgeville")                  # that town's; or at=(3109, 3499), avoid=["Al Kharid"]
            bot.make("Iron platebody")                            # an anvil (needs a hammer and the bars)
            bot.make("Oak shortbow (u)", using=("Knife", "Oak logs"))      # one item on the other
            bot.make("Bow string", using="Flax", at="spinning wheel")      # an item on an object

        `amount`: how many (without it, all it can). Returns how many it made: smelting iron fails now and then, so 28
        ore can give 14 bars. A CantDo error says why it can't."""
        have = self.inv_count(product)
        want = amount or 10_000
        smith = SMITHING.match(product) if using is None else None
        if using is None and not smith and not product.lower().endswith(" bar"):
            raise CantDo(f"How is {product} made? Say using=(\"Knife\", \"Oak logs\") for two items, or using=\"Flax\", at=\"spinning wheel\"")
        stuck, kind = 0, None
        if isinstance(at, str) and at.lower() in PLACES:
            kind, at = at.lower(), None
        while self.inv_count(product) - have < want and stuck < 3:
            before = self.inv_count(product)
            left = want - (before - have)
            self.new_messages()
            if smith:
                bar = {"adamant": "Adamantite", "rune": "Runite"}.get(smith.group(1).lower(), smith.group(1).capitalize()) + " bar"
                if not self.inv_items(bar):
                    break
                self._click(self._walk_up("anvil", at, avoid, wilderness), "Smith")
                if not self.wait_until(lambda: "smithing" in self.state()["interfaces"], timeout=8):
                    self._check_needs(product)
                    stuck += 1
                    continue
                button = smith.group(2).lower()
                if amount is None or left >= 28:
                    self.click("smithing:make_all")
                    self.wait_ticks(1)
                    self.click(f"smithing:{SMITH_BUTTONS.get(button, button.replace(' ', ''))}")
                else:
                    self.click("smithing:make_1")
                    self.wait_ticks(1)
                    self.click(f"smithing:{SMITH_BUTTONS.get(button, button.replace(' ', ''))}")
            else:
                if using is None:
                    self._click(self._walk_up("furnace", at, avoid, wilderness), "Smelt")
                elif isinstance(using, (tuple, list)):
                    one, two = (next(iter(self.inv_items(n)), None) for n in using)
                    if one is None or two is None:
                        break
                    self.use_on_item(one, two)
                else:
                    if kind is None:
                        raise CantDo(f"Use {using} on what? Say at=\"spinning wheel\", \"range\", \"loom\"...")
                    item = next(iter(self.inv_items(using)), None)
                    if item is None:
                        break
                    self.use_on_loc(item, self._walk_up(kind, at, avoid, wilderness))
                if not self._pick_product(product, left if amount else None):
                    self._check_needs(product)
                    if self.inv_count(product) <= before:
                        stuck += 1
                    continue
            self.wait_until_started(4)
            self.wait_until(lambda: self.inv_count(product) - have >= want or self.doing() in ("idle", "talking", "dead"), timeout=120)
            self.wait_until_done(120)
            if self.dialog():                      # a level: it stopped the batch
                self.continue_dialog()
                self.wait_ticks(1)
            if self.inv_count(product) > before:
                stuck = 0
                continue
            self._check_needs(product)
            stuck += 1
        made = self.inv_count(product) - have
        if not made:
            why = "claws need Death Plateau done" if smith and smith.group(2).lower() == "claws" else "not enough materials, or it can't be made here"
            raise CantDo(f"Couldn't make any {product}: {why}{self._said()}")
        return made

    def cook(self, raw, amount=None, at=None, avoid=()):
        """Cook the raw food carried (bot.cook("Raw lobster")) on the nearest range, or at="Catherby". Returns how many it put
        on, burnt ones too."""
        start = self.inv_count(raw)
        if not start:
            raise CantDo(f"No {_text(raw)} in the backpack")
        want, stuck = min(amount or start, start), 0
        while start - self.inv_count(raw) < want and stuck < 3:
            before = self.inv_count(raw)
            if not before:
                break
            self.new_messages()
            station = self._walk_up("range", at, avoid)
            self.use_on_loc(self.inv_items(raw)[0], station)
            self._pick_product(None, want - (start - before))
            self.wait_until_started(4)
            self.wait_until_done(150)
            if self.inv_count(raw) >= before:
                stuck += 0 if self._check_needs(raw, station) else 1
            else:
                stuck = 0
        done = start - self.inv_count(raw)
        if not done:
            raise CantDo(f"Couldn't cook {_text(raw)}{self._said()}")
        return done

    def _pick_product(self, product, amount=None, timeout=8):
        """Choose `product` in the "What would you like to make?" window (None: the first). False: the window didn't come."""
        if not self.wait_until(lambda: (self.dialog() or {}).get("options") or self.doing() == "working", timeout):
            return False
        dialog = self.dialog() or {}
        options = dialog.get("options") or []
        if dialog.get("interface") != "skillmulti":
            return self.doing() == "working"       # it makes the only thing there is
        pick = 0
        if product is not None:
            plain = [re.sub(r"<[^>]*>", "", o).strip().lower() for o in options]
            wanted = product.lower()
            pick = next((i for i, o in enumerate(plain) if o == wanted), None)
            if pick is None:
                pick = next((i for i, o in enumerate(plain) if o and (wanted.startswith(o) or wanted in o)), None)
            if pick is None:
                self.close_interface()
                raise CantDo(f"{product} isn't in the menu (it has: {', '.join(options)})")
        most = dialog.get("max")
        self.choose(pick + 1, None if amount is None or (most and amount >= most) else amount)
        self.wait_ticks(1)
        return True

    def _check_needs(self, what, station=None):
        """Raises when the game said why it can't. A station that's shut for this character (Lumbridge castle's range before
        Cook's Assistant) is remembered instead: True, and the next try goes to another one."""
        said = self.new_messages()
        trouble = next((m for m in said if _NEEDS.search(m)), None)
        if trouble and station and re.search(r"complete|to use this|not allowed", trouble, re.I):
            self.log(f"{trouble} Trying another one.")
            self._shut.add((station["x"], station["z"]))
            if self.dialog():
                self.close_interface()
            return True
        if trouble:
            raise CantDo(f"Can't do that with {_text(what)}: {trouble}")

    def _said(self):
        said = [m for m in self.new_messages() if m][-2:]
        return f" (the game said: {' / '.join(said)})" if said else ""

    def _mind_yourself(self, eat_at):
        if self.doing() == "dead":
            self.wait_until(lambda: self.doing() != "dead", 20)
            raise CantDo("The character died")
        if eat_at and self.food():
            self.eat_below(eat_at)

    # --- fighting ----------------------------------------------------------------------------

    def fight(self, monster, kills=None, loot=(), at=None, avoid=(), wilderness=False, eat_at=50, leave_at=25, bury=False,
              stop_when=None):
        """Fight monsters by name: finds them, eats, takes the loot and goes on to the next.

            bot.fight("Cow", kills=20, loot=["Cowhide"])
            bot.fight(["Goblin", "Giant rat"], eat_at=60, stop_when=lambda: bot.level("Attack") >= 20)

        `loot`: names to pick up, or a number: anything worth that much. It stops when the backpack is full of loot, when
        `stop_when` is true, or when it's under `leave_at` % hitpoints with no food (then it walks to a bank first).
        Returns the kills."""
        names = (monster,) if isinstance(monster, str) else tuple(monster)
        done, skip, spots = 0, {}, []
        while (kills is None or done < kills) and not (stop_when and stop_when()):
            self._mind_yourself(eat_at)
            if self.hp_percent() < leave_at and not self.food():
                self.log("Out of food and hurt: leaving the fight")
                self.go_to_bank()
                break
            if loot and self.inv_full():
                break
            now = time.time()
            mine = [n for n in self.attackers() if n["name"] in names]
            free = mine or [n for n in self.find_npcs(None, "Attack") if n["name"].lower() in {x.lower() for x in names}
                            and not n.get("fightingOther") and (n.get("hp") or 1) > 0 and skip.get(n["index"], 0) < now and n["distance"] <= 15]
            if not free:
                if spots is None or not spots:
                    spots = self.places(names, 5, option="Attack", near=at, avoid=avoid, wilderness=wilderness)
                    if not spots:
                        self.place(names, option="Attack", near=at, avoid=avoid, wilderness=wilderness)
                spot = spots.pop(0)
                if max(abs(spot["x"] - self.position[0]), abs(spot["z"] - self.position[1])) > 8:
                    self.go_to(spot)
                else:
                    self.wait_ticks(5)             # all dead: they come back
                continue
            died_at = self._fight_one(min(free, key=lambda n: n["distance"]), eat_at, leave_at)
            if died_at is None:
                skip[min(free, key=lambda n: n["distance"])["index"]] = now + 60
                continue
            done += 1
            if loot:
                self.loot(loot, at=died_at)
            if bury:
                self.loot(re.compile("bones$", re.I), at=died_at)
                for bones in self.inv_items(re.compile("bones$", re.I)):
                    self.item_option(bones, "Bury")
                    self.wait_ticks(2)
        return done

    def _fight_one(self, npc, eat_at, leave_at):
        """Fight one monster until it dies: the tile it died on, or None (couldn't reach it, it got away, or no food)."""
        self.new_messages()
        self.attack(npc)
        last, idle, clicks, end = (npc["x"], npc["z"]), 0, 1, time.time() + 120
        while time.time() < end:
            self.wait_ticks(1)
            if any("can't reach" in m.lower() or "already under attack" in m.lower() for m in self.new_messages()):
                return None
            alive = next((n for n in self.state()["npcs"] if n["index"] == npc["index"]), None)
            if alive is None or (alive.get("hp") or 0) <= 0:
                # Its drop falls when it's gone, after it has fallen over.
                self.wait_until(lambda: all(n["index"] != npc["index"] for n in self.state()["npcs"]), timeout=8)
                return last
            last = (alive["x"], alive["z"])
            if self.hp_percent() < eat_at:
                if self.eat():
                    self.attack(alive)
                elif self.hp_percent() < leave_at:
                    return None
            idle = idle + 1 if self.doing() == "idle" else 0
            if idle >= 4:
                if clicks >= 3:
                    return None
                clicks, idle = clicks + 1, 0
                self.attack(alive)
        return None

    def loot(self, what=None, radius=3, mine_only=True, at=None):
        """Pick up things from the ground: names, or a number (anything worth that much), or None for everything. Only
        what your own kills dropped, unless mine_only=False (what you dropped yourself, or anybody). Returns how many piles
        it took."""
        x, z = at or self.position[:2]
        least = what if isinstance(what, (int, float)) and not isinstance(what, bool) else None
        match = [_matcher(w) for w in ([what] if isinstance(what, (str, re.Pattern)) else what)] if what and least is None else None

        def piles():
            return [g for g in self.state()["groundItems"] if max(abs(g["x"] - x), abs(g["z"] - z)) <= radius
                    and (g.get("mine", True) or not mine_only) and (match is None or any(m(g["name"]) for m in match))
                    and (least is None or (g.get("value") or 0) * g["count"] >= least) and (g["id"], g["x"], g["z"]) not in skip]

        skip, taken = set(), 0
        self.wait_until(piles, timeout=2)          # a drop shows a moment after the kill
        while not self.inv_full() and piles():
            pile = min(piles(), key=lambda g: g["distance"])
            before = sum(i["count"] for i in self.inventory())
            self.take(pile)
            if self.wait_until(lambda: sum(i["count"] for i in self.inventory()) > before, timeout=6):
                taken += 1
            else:
                skip.add((pile["id"], pile["x"], pile["z"]))
        return taken

    def set_attack_style(self, style):
        """The combat tab's style: "accurate", "aggressive", "controlled" or "defensive", the skill it trains ("attack",
        "strength", "defence"), or the button's number 0-3. A weapon with three styles has no button 2."""
        button = style if isinstance(style, int) else ATTACK_STYLES.get(style.lower())
        if button is None:
            raise ValueError(f"No attack style '{style}': {', '.join(ATTACK_STYLES)} or 0-3")
        self.click(f"combat_interface:{button}")
        self.wait_ticks(1)

    def auto_retaliate(self, on=True):
        """Turn Auto Retaliate on or off."""
        if self.activity()["autoRetaliate"] != on:
            self.click("combat_interface:retaliate")
            self.wait_ticks(1)
        return self.activity()["autoRetaliate"] == on

    # --- talking -----------------------------------------------------------------------------

    def talk_to(self, npc, answers=(), at=None, option="Talk-to", timeout=120):
        """Walk to someone, talk and pick the answers, to the end of the chat. Returns the lines that were said.

            bot.talk_to("Cook", ["What's wrong?", "I'm always happy to help a cook in distress."])

        An answer can be a part of the option's text, and each choice takes the first of `answers` that's on it. A choice
        with none of them stops with a CantDo error that lists the options (the chat stays open)."""
        answers = [answers] if isinstance(answers, str) else list(answers)
        if self._in_view((npc,), option) is None or at is not None:
            self.go_to(self.place(npc, option=option, near=at))
        lines, end, opened = [], time.time() + timeout, False
        for _ in range(3):
            who = self._in_view((npc,), option, 20)
            if who is None:
                self.wait_ticks(3)
                continue
            self.new_messages()
            self._click(who, option)
            if self.wait_until(self.dialog, timeout=12):
                opened = True
                break
        if not opened:
            raise CantDo(f"{npc} doesn't answer{self._said()}" if who else f"{npc} isn't here")
        quiet = 0
        while time.time() < end and quiet < 3:
            dialog = self.dialog()
            if not dialog:
                quiet += 1
                self.wait_ticks(1)
                continue
            quiet = 0
            if dialog.get("interface") in ("count", "obj", "string", "name"):
                return lines                       # it asks for something typed: the script's own business
            options = [o for o in dialog.get("options") or [] if o]
            if options:
                pick = next((i for a in answers for i, o in enumerate(dialog["options"]) if o and o.lower() == a.lower()), None)
                if pick is None:
                    pick = next((i for a in answers for i, o in enumerate(dialog["options"]) if o and a.lower() in o.lower()), None)
                if pick is None:
                    raise CantDo(f"{npc} asks for a choice and none of your answers is there. The options: {' | '.join(options)}")
                self.choose(pick + 1)
            else:
                text = " ".join(dialog.get("texts") or [])
                if text and (not lines or lines[-1] != text):
                    lines.append(text)
                self.continue_dialog()
            self.wait_ticks(1)
        return lines

    # --- puzzles -----------------------------------------------------------------------------

    def barrows_puzzle(self):
        """The "which shape comes next" puzzle on the Barrows chest room's door while it's on the screen, else None.

        {"sequence": [three shapes in a row], "choices": [the shapes on the buttons a, b and c]}, each shape a picture's
        number. The right choice is the number three below the first one in the row."""
        return ((self.state().get("minigames") or {}).get("barrows") or {}).get("puzzle")

    def solve_barrows_puzzle(self):
        """Click the right shape on the Barrows door puzzle. True when it was solved, False when no puzzle is open.

            bot.interact_loc(door, "Open")
            bot.wait_ticks(3)
            bot.solve_barrows_puzzle()

        The right answer also takes you through the door."""
        puzzle = self.barrows_puzzle()
        if not puzzle:
            return False
        self.click("barrows_puzzle:" + "abc"[puzzle["choices"].index(puzzle["sequence"][0] - 3)])
        return self.wait_until(lambda: not self.barrows_puzzle(), timeout=6)

    # --- numbers -----------------------------------------------------------------------------

    def xp_to_level(self, skill, level=None):
        """The xp still needed for `level` (without it, the next one). 0 when it's there."""
        level = level or min(99, self.level(skill) + 1)
        return max(0, xp_at(level) - self.xp(skill))

    # --- waiting -----------------------------------------------------------------------------

    def wait_ticks(self, ticks=1):
        time.sleep(TICK * ticks)

    def wait_until(self, predicate, timeout=30, poll=0.3):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(poll)
        return False

    def idle(self):
        p = self.player
        return not p["interacting"] and not p["hasRoute"] and not p["moving"]

    def log(self, message):
        print(message, flush=True)
        report_activity(self.name, str(message))


def _op_index(ops, option):
    if not ops or option is None:
        return None
    for i, op in enumerate(ops):
        if op and op.lower() == option.lower():
            return i + 1
    return None


# Options the game client shows when the cache leaves the slot empty: inventory items get "Drop"
# as option 5 and ground items get "Take" as option 3.
DEFAULT_OPS = {"drop": 5, "take": 3}


def _op(entity, option):
    if option is None:
        return 1
    index = _op_index(entity.get("ops"), option)
    if index is None:
        ops = entity.get("ops") or []
        default = DEFAULT_OPS.get(option.lower())
        if default and (len(ops) < default or ops[default - 1] is None):
            return default
        raise GatewayError(f"{entity.get('name')} has no option '{option}' (options: {entity.get('ops')})")
    return index


def script_options(options):
    """The options a script offers, with the player's choices.

    A script declares them at the top as OPTIONS = {"cook": ("Cook the chicken", True), ...}
    (name: (label, default)). A True/False default is a checkbox, a whole number a number field
    (e.g. a level goal). The hub shows them on the script's card and the client asks for them when
    you press Run; the choices are saved in .options.json next to the script. On the command line
    --no-<name> / --<name> (checkboxes) and --<name> 50 (numbers) win. Returns {name: value}.
    """
    script = Path(sys.argv[0]).resolve()
    saved = {}
    try:
        saved = json.loads((script.parent / ".options.json").read_text(encoding="utf-8")).get(script.name, {})
    except (OSError, ValueError, AttributeError):
        pass
    args = sys.argv[1:]
    chosen = {}
    for name, (_label, default) in options.items():
        if isinstance(default, bool):
            value = bool(saved.get(name, default))
            if f"--no-{name}" in args:
                value = False
            elif f"--{name}" in args:
                value = True
        else:
            try:
                value = int(saved.get(name, default))
            except (TypeError, ValueError):
                value = int(default)
            if f"--{name}" in args and args.index(f"--{name}") + 1 < len(args):
                try:
                    value = int(args[args.index(f"--{name}") + 1])
                except ValueError:
                    pass
        chosen[name] = value
    return chosen


def _process_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5                   # access denied: it exists
    try:
        code = ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def stop_stray_brain():
    """Script-problems log 2026-11-10: AIO brains from the night before kept running next to the new ones, so each
    character did two things at once (one thieved while the other chopped, quested and banked). AIO.py writes the
    character's owner (bots/<main>/.aio_owner[.<clone>].json) and tags its scripts with AIO_BRAIN; a script an
    older brain started (no tag, a different live owner) stops that brain, and itself with it."""
    args = sys.argv[1:]
    if ("--main" in args or (args and not args[0].startswith("--"))
            or Path(sys.argv[0]).name == "AIO.py" or not os.environ.get("RS_BOT")):
        return   # started by the hub or by hand
    main_name = (os.environ.get("BOT_MAIN") or "simba").lower()
    character = os.environ["RS_BOT"].lower()
    owner_file = (Path(__file__).resolve().parents[1] / "bots" / main_name
                  / (".aio_owner.json" if character == main_name else f".aio_owner.{character}.json"))
    if os.environ.get("AIO_BRAIN"):
        _watch_owner(owner_file, os.environ["AIO_BRAIN"], character)
        return   # started by the new AIO
    try:
        owner = int(json.loads(owner_file.read_text()).get("pid") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return
    parent = os.getppid()
    if not owner or owner == parent or not _process_alive(owner):
        return
    print(f"Stopped: an older AIO brain (process {parent}) started this while a newer one (process {owner}) runs "
          f"{character}: stopping the older brain.", flush=True)
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(parent)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        import signal
        try:
            os.kill(parent, signal.SIGKILL)
        except OSError:
            pass
    raise SystemExit(3)


def _watch_owner(owner_file, brain, character):
    """Script-problems log 2026-11-10 16:57: a new brain took cyril over while its old brain's Runecrafting kept
    running, so for 15 minutes one script ran to the Body altar while the other thieved with the same backpack. A
    script its brain tagged (AIO_BRAIN) stops itself once another live brain owns the character."""
    def watch():
        while True:
            time.sleep(20)
            try:
                owner = json.loads(owner_file.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(owner, dict) or owner.get("id") in (None, brain):
                continue
            if not _process_alive(int(owner.get("pid") or 0)):
                continue
            print(f"Stopped: a newer AIO brain (process {owner.get('pid')}) runs {character} now.", flush=True)
            os._exit(3)

    threading.Thread(target=watch, name="aio-owner-watch", daemon=True).start()


def run(main):
    """Run `main(bot)` for the character named on the command line.

    python Mining.py <character> [--main <main>]

    The password comes from bots/<main>/bot.env (clones use their main's password).
    """
    stop_stray_brain()
    args = sys.argv[1:]
    script_main = Path(sys.argv[0]).resolve().parent.name
    # AIO starts skill scripts with no character on the command line: it sets BOT_MAIN (the main) and RS_BOT
    # (the main or a clone) instead, like lib/core.py reads (problems log 2026-11-09: Construction and Slayer
    # tried to sign in as "botscape", the scripts folder's name).
    main_name = (args[args.index("--main") + 1] if "--main" in args
                 else os.environ.get("BOT_MAIN") or script_main)
    character = (args[0] if args and not args[0].startswith("--")
                 else os.environ.get("RS_BOT") or main_name)
    env = read_env(main_name)
    os.environ.setdefault("BOT_MAIN", main_name)      # Bot signs in as the main (see Bot.__init__)
    bot = Bot(character, env.get("PASSWORD"))
    try:
        bot.login()
        bot.log(f"Starting {SCRIPT_NAME} at {bot.position[0]}, {bot.position[1]}")
        main(bot)
    except KeyboardInterrupt:
        pass
    except GatewayError as e:
        bot.log(f"Stopped: {e}")
        sys.exit(1)
    finally:
        report_activity(character, "")
