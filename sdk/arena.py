"""Bot Scape AI Arena: write your own fighting script.

Your script is one function, fight(f), called once every game tick (0.6 s) while your bot is in an Arena fight. It
reads the fight from `f` and says what to do this tick:

    from arena import run_fighter

    def fight(f):
        if f.me.hp < 50:
            f.eat()                         # your food
        f.pray_against(f.them.style)        # protect from what they hit with
        f.attack("range")                   # ice barrage, blood barrage, range, melee, spec, spec 2

    run_fighter(fight)

Start it from the hub (AI Arena > My bots) or yourself: python "My Fighter.py" <your character>. It runs on your PC and
waits for your bot's fights (Practice fight, or the ladder's Find a match); the server fights your bot with what it says.
If your script stops answering, the server's basic fighter takes over your bot until it's back.

What `f` has (all read-only):

    f.me / f.them      the two bots:
        .hp .max_hp            hitpoints
        .prayer .max_prayer    prayer points
        .spec                  special attack energy, 0-100
        .frozen                ticks left frozen (0: can move)
        .style                 what's in their hands: "mage", "range", "melee", "spec", "spec 2" (or None)
        .protect               their protection prayer: "magic", "missiles", "melee" (or None)
        .x .z                  where they stand
        .attack_in             ticks until their weapon can attack again (0: it can now)
        .since_attack          ticks since they last attacked (100: not yet this fight)
        .run_energy .running   run energy 0-100 % and whether run is on (the server turns it back on at 10 %)
        .weight                what they carry, in kg (heavier: run energy drains faster)
    f.me only:
        .food .karambwans .brews .restores      what's left in your backpack (brews and restores in doses)
        .potions                                 the loadout's other potions: [{"name": ..., "doses": ...}]
    f.distance         tiles between the bots
    f.tick             ticks into the fight
    f.opponent         who you're fighting
    f.rated            a ladder match (True) or practice (False)

What you can do this tick (one of each kind; the last call of a kind wins):

    f.attack(style)            "ice barrage", "blood barrage", "range", "melee", "spec", "spec 2"
                               (switches to that weapon's gear and attacks)
    f.pray(name)               "protect magic", "protect missiles", "protect melee"
    f.pray_against(style)      the protection prayer for their style
    f.eat() / f.eat_karambwan() / f.eat_both()
    f.brew() / f.restore() / f.potion(n)     n = 1, 2, 3: the loadout's potions in order
    f.step(direction)          "N", "NE", "E", "SE", "S", "SW", "W", "NW"
    f.walk_to_them() / f.step_away() / f.open_door()
    f.direction_to_them()      the step towards them ("N", "SW", ...), or None

Doing nothing in a tick keeps your bot doing what it's doing (an attack goes on). f.log("text") writes to the hub.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import botscape  # noqa: E402

TICK = 0.6
STYLES = ("ice barrage", "blood barrage", "range", "melee", "spec", "spec 2")
PRAYERS = ("protect magic", "protect missiles", "protect melee")
DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
AGAINST = {"mage": "protect magic", "range": "protect missiles", "melee": "protect melee", "spec": "protect melee",
           "spec 2": "protect melee"}


class Side:
    """One bot in the fight (f.me, f.them)."""

    def __init__(self, d):
        self._d = d or {}
        self.hp = self._d.get("hp", 0)
        self.max_hp = self._d.get("maxHp", 99)
        self.prayer = self._d.get("prayer", 0)
        self.max_prayer = self._d.get("maxPrayer", 99)
        self.spec = self._d.get("spec", 0)
        self.frozen = self._d.get("frozen", 0)
        self.style = self._d.get("style")
        self.protect = self._d.get("protect")
        self.x = self._d.get("x")
        self.z = self._d.get("z")
        self.attack_in = self._d.get("attackIn", 0)
        self.since_attack = self._d.get("sinceAttack", 100)
        self.run_energy = self._d.get("runEnergy", 100)
        self.running = bool(self._d.get("running", True))
        self.weight = self._d.get("weight", 0)
        s = self._d.get("supplies") or {}
        self.food = s.get("food", 0)
        self.karambwans = s.get("karambwan", 0)
        self.brews = s.get("brews", 0)
        self.restores = s.get("restores", 0)
        self.potions = s.get("potions", [])

    def __repr__(self):
        return f"<{self.style or 'no weapon'} hp {self.hp}/{self.max_hp} prayer {self.prayer} spec {self.spec}>"


class Fight:
    """One tick of your bot's fight: read it, say what to do (see the module's help)."""

    def __init__(self, view):
        self.match = view.get("match")
        self.phase = view.get("phase")
        self.tick = view.get("tick", 0)
        self.opponent = view.get("opponent")
        self.rated = bool(view.get("rated"))
        self.distance = view.get("distance", 0)
        self.me = Side(view.get("me"))
        self.them = Side(view.get("them"))
        self.moves = {}

    def attack(self, style):
        if style not in STYLES:
            raise ValueError(f"attack: one of {', '.join(STYLES)}")
        self.moves["attack"] = style

    def pray(self, name):
        if name not in PRAYERS:
            raise ValueError(f"pray: one of {', '.join(PRAYERS)}")
        self.moves["prayer"] = name

    def pray_against(self, style):
        if style in AGAINST:
            self.moves["prayer"] = AGAINST[style]

    def eat(self):
        self.moves["consume"] = "food"

    def eat_karambwan(self):
        self.moves["consume"] = "karambwan"

    def eat_both(self):
        self.moves["consume"] = "food+karambwan"

    def brew(self):
        self.moves["consume"] = "brew"

    def restore(self):
        self.moves["consume"] = "restore"

    def potion(self, n):
        if n not in (1, 2, 3):
            raise ValueError("potion: 1, 2 or 3")
        self.moves["consume"] = f"potion {n}"

    def step(self, direction):
        if direction not in DIRECTIONS:
            raise ValueError(f"step: one of {', '.join(DIRECTIONS)}")
        self.moves["move"] = f"step {direction}"

    def direction_to_them(self):
        """The step ("N", "SW", ...) that goes towards them; its opposite (away()) goes away. None on the same tile."""
        if None in (self.me.x, self.me.z, self.them.x, self.them.z):
            return None
        dx = (self.them.x > self.me.x) - (self.them.x < self.me.x)
        dz = (self.them.z > self.me.z) - (self.them.z < self.me.z)
        return {(0, 1): "N", (1, 1): "NE", (1, 0): "E", (1, -1): "SE", (0, -1): "S", (-1, -1): "SW", (-1, 0): "W",
                (-1, 1): "NW"}.get((dx, dz))

    def step_away(self):
        """A step straight away from them (to get out of their melee reach)."""
        d = self.direction_to_them()
        if d:
            self.step({"N": "S", "NE": "SW", "E": "W", "SE": "NW", "S": "N", "SW": "NE", "W": "E", "NW": "SE"}[d])

    def walk_to_them(self):
        self.moves["move"] = "walk to them"

    def open_door(self):
        self.moves["move"] = "open door"

    @staticmethod
    def log(text):
        print(text, flush=True)


def run_fighter(fight):
    """Sign in, then call fight(f) every tick of every Arena fight your bot is in, until you stop the script."""
    args = sys.argv[1:]
    main = (args[0] if args and not args[0].startswith("--") else os.environ.get("BOT_MAIN")
            or os.path.basename(os.path.dirname(os.path.abspath(sys.argv[0]))))
    if not botscape.TOKEN:
        botscape.sign_in(main, botscape.read_env(main).get("PASSWORD"))
    # The hub runs a practice opponent that's your own script (itself, or another of yours) as your second fighter.
    side = "?side=2" if os.environ.get("BOTSCAPE_ARENA_SIDE") == "2" else ""
    who = f"{main}'s practice opponent" if side else main
    print(f"Fight script ready for {who}: waiting for a fight (Practice fight or Find a match in the hub).", flush=True)
    last = None
    in_fight = None
    while True:
        try:
            view = botscape.request("GET", "/arena/fight" + side, timeout=5)
        except botscape.GatewayError as e:
            # Signed out (the server restarted and forgot the sign-in): end with code 3, the hub starts it again signed
            # in (user-reported 2026-12-13: "Not allowed: sign in as this character first", retried forever).
            if "sign in" in str(e).lower() or "not allowed" in str(e).lower():
                if botscape.CREDENTIALS:
                    botscape.sign_in(*botscape.CREDENTIALS)
                    continue
                print("Signed out by the server (it restarted): the hub starts this script again.", flush=True)
                sys.exit(3)
            print(f"Can't reach the server ({e}); trying again.", flush=True)
            time.sleep(3)
            continue
        match = view.get("match")
        if match != in_fight:
            print(f"Fight #{match} against {view.get('opponent')}" if match else "The fight is over.", flush=True)
            in_fight = match
        if match and view.get("phase") == "fight" and (match, view.get("tick")) != last:
            last = (match, view.get("tick"))
            f = Fight(view)
            try:
                fight(f)
            except Exception as e:  # noqa: BLE001 - a bug in one tick: say it, keep fighting
                print(f"Your fight() failed this tick: {type(e).__name__}: {e}", flush=True)
            if f.moves:
                try:
                    botscape.request("POST", "/arena/fight" + side, f.moves, timeout=5)
                except botscape.GatewayError as e:
                    print(f"The server refused the moves {f.moves}: {e}", flush=True)
        time.sleep(0.15 if match else 1.0)
