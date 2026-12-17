"""Helpers shared by the small Bot Scape original scripts around Lumbridge (the vote shop's scripts:
Lumby Cow Killer, Lumby Thiever, Lumby & Draynor Fisher, Lumby Cowhide Crafter). They use the SDK's Bot
(sdk/botscape.py), like the Lumby Chicken Killer, not lib/core.py.
"""

import re
import sys
import time

from botscape import GatewayError

LUMBRIDGE_BANK = (3208, 3220, 2)   # Lumbridge castle's bank, top floor
DRAYNOR_BANK = (3092, 3243, 0)
AL_KHARID_BANK = (3269, 3167, 0)
GATE_WEST, GATE_EAST = (3266, 3227, 0), (3271, 3227, 0)   # the Lumbridge / Al Kharid toll gate
FOOD = ["Cooked chicken", "Cooked meat", "Shrimps", "Anchovies", "Sardine", "Herring", "Bread", "Trout",
        "Salmon", "Tuna", "Lobster", "Cake", "2/3 cake", "Slice of cake"]


class Stop(Exception):
    """The script can't go on (no coins, no route...): the message says why. retry=True for what may work again
    in a while (no route): the script exits with an error code, so the website / hub starts it again later."""

    def __init__(self, message, retry=False):
        super().__init__(message)
        self.retry = retry


# A lost connection to the game server (a server restart or update): not the script's fault.
LOST = re.compile(r"No such bot|not reachable|timed out|Connection|not logged in|offline|refused", re.I)


def near(bot, spot, distance):
    x, z, level = bot.position
    return level == (spot[2] if len(spot) > 2 else 0) and abs(x - spot[0]) <= distance and abs(z - spot[1]) <= distance


def in_al_kharid(x, z):
    return x >= 3268 and 3100 <= z <= 3300


def go(bot, spot, tolerance=1):
    """Walk anywhere (the server plans the route), paying the Al Kharid toll gate when the trip crosses it:
    the route planner doesn't go through the gate."""
    if near(bot, spot, tolerance):
        return True
    x, z, _ = bot.position
    if in_al_kharid(spot[0], spot[1]) != in_al_kharid(x, z):
        cross_toll(bot, east=in_al_kharid(spot[0], spot[1]))
    level = spot[2] if len(spot) > 2 else 0
    if not bot.travel(spot[0], spot[1], level=level, tolerance=tolerance):
        # AIO bots: a teleport that didn't work made the whole trip give up. Once more before stopping.
        bot.log("The trip gave up: trying once more")
        bot.wait_ticks(5)
        if not bot.travel(spot[0], spot[1], level=level, tolerance=tolerance):
            raise Stop(f"No route to {spot[0]}, {spot[1]}", retry=True)
    return True


def cross_toll(bot, east):
    """Talk to a border guard and pay the 10 gp toll (free after Prince Ali Rescue)."""
    def through():
        x, z, _ = bot.position
        return in_al_kharid(x, z) == east

    if through():
        return
    if bot.inv_count("Coins") < 10:
        # AIO bots (problems log 2026-11-09): the coins were in the bank, not carried. Fetch them from the bank on
        # this side of the gate first.
        bot.log("Fetching coins from the bank for the Al Kharid toll")
        go(bot, LUMBRIDGE_BANK if east else AL_KHARID_BANK, tolerance=3)
        if bot.open_bank():
            take(bot, "Coins", 100)
            bot.close_interface()
    if bot.inv_count("Coins") < 10:
        raise Stop("The Al Kharid toll gate costs 10 coins and there are none in the backpack or bank")
    bot.log(f"Paying the toll to go {'into' if east else 'out of'} Al Kharid")
    bot.travel(*(GATE_WEST if east else GATE_EAST)[:2], level=0, tolerance=1)
    for _ in range(30):
        if through():
            bot.close_interface()
            return
        dialog = bot.dialog()
        if dialog:
            options = dialog.get("options") or []
            yes = next((i + 1 for i, o in enumerate(options) if re.search(r"\byes\b", o, re.I)), None)
            if yes:
                bot.choose(yes)
            elif options:
                bot.choose(1)
            else:
                bot.continue_dialog()
        else:
            guard = bot.find_npc(re.compile(r"^Border guard$", re.I), "Talk-to")
            if guard:
                bot.interact_npc(guard, "Talk-to")
        bot.wait_ticks(2)
    if not through():
        raise Stop("Couldn't get through the Al Kharid toll gate")


def bank(bot, spot, keep=()):
    """Bank everything carried except `keep` (names) at the bank at `spot`; leaves the bank open."""
    # Lamps rubbed and coin pouches opened first: the bank refuses them (lib/inventory_cleanup.py).
    from lib import inventory_cleanup
    inventory_cleanup.clean(bot)
    go(bot, spot, tolerance=3)
    if not bot.open_bank():
        raise Stop("Couldn't open the bank")
    bot.wait_ticks(1)
    if not any(i["name"] in keep for i in bot.inventory()):
        bot.deposit_inventory()
        return
    for _ in range(30):
        item = next((i for i in bot.inventory() if i["name"] not in keep), None)
        if item is None:
            return
        bot.deposit(item, "all")
        bot.wait_ticks(1)


def banked(bot, name):
    return sum(i.get("count", 1) for i in bot.bank() if i["name"] == name)


def take(bot, name, amount):
    """Withdraw `amount` (or "all") of `name` from the open bank, if there is any. True if some came out."""
    if not banked(bot, name):
        return False
    before = bot.inv_count(name)
    try:
        bot.withdraw(name, amount)
    except GatewayError:
        return False
    # Only when it really arrived: with a full backpack the withdraw does nothing (AIO bot, 2026-11-10: a backpack of
    # leather, "No small fishing net: looking in the bank" every 1.5 s for 20 minutes).
    return bot.wait_until(lambda: bot.inv_count(name) > before, timeout=3)


def hp(bot):
    h = bot.stats()["hitpoints"]
    return h["level"], h["base"]


def eat_if_hurt(bot, below=0.5):
    """Eat when hitpoints are under `below` of the maximum. False when hurt and there's no food."""
    level, base = hp(bot)
    if level >= base * below:
        return True
    food = next((i for i in bot.inventory() if i["name"] in FOOD), None)
    if food is None:
        return False
    bot.item_option(food, "Eat")
    bot.wait_ticks(2)
    return True


# The combat tab's style buttons: accurate trains Attack, aggressive Strength, defensive Defence.
STYLE_BUTTON = {"attack": "combat_interface:0", "strength": "combat_interface:1", "defence": "combat_interface:3"}
_training = {"skill": None}


def train_toward(bot, goals):
    """Fight in the style of the skill furthest below its goal. False once every goal is reached."""
    behind = [skill for skill, level in goals.items() if bot.level(skill) < level]
    if not behind:
        return False
    skill = min(behind, key=bot.level)
    if _training["skill"] != skill:
        bot.click(STYLE_BUTTON[skill])
        bot.wait_ticks(1)
        _training["skill"] = skill
        bot.log(f"Training {skill.title()} ({bot.level(skill)} of {goals[skill]})")
    return True


def goals_from(options):
    return {s: options[f"{s}_goal"] for s in ("attack", "strength", "defence") if options.get(f"{s}_goal", 0) > 0}


_unreachable = {}


def pick_target(bot, names, center, radius):
    """The monster to attack next: the one already hitting us first, then the nearest free one near
    `center` (not hurt, not next to another player, not one we couldn't reach lately)."""
    state = bot.state()
    me = bot.name.lower()
    others = [p for p in state.get("players", []) if (p.get("name") or "").lower() != me]
    mobs = [n for n in state["npcs"] if n["name"] in names and (n.get("hp") or 0) > 0]

    def hurt(n):
        return (n.get("hp") or 0) < (n.get("maxHp") or 0)

    attacker = next((n for n in mobs if n.get("fightingMe") or (n["distance"] <= 1 and hurt(n))), None)
    if attacker:
        return attacker
    now = time.time()
    # User-reported (2026-11-11: bots stood idle among free chickens and cows): the server says which ones are
    # fighting someone else; "next to another player" left nothing free in a crowded field. Older servers
    # without the flag: the old rule (not hurt, nobody next to it).
    def taken(n):
        if "fightingOther" in n:
            return n["fightingOther"]
        return hurt(n) or any(abs(p["x"] - n["x"]) <= 1 and abs(p["z"] - n["z"]) <= 1 for p in others)
    free = [n for n in mobs if not taken(n) and _unreachable.get(n["index"], 0) < now
            and abs(n["x"] - center[0]) <= radius and abs(n["z"] - center[1]) <= radius]
    return min(free, key=lambda n: n["distance"]) if free else None


def cant_reach(bot, ticks=2):   # the "can't reach" message comes within a tick or two
    for _ in range(ticks):
        bot.wait_ticks(1)
        if any("can't reach" in m.lower() for m in bot.new_messages()):
            return True
    return False


def fight(bot, npc, timeout=40):
    """Attack `npc` and fight it until it dies. Returns where it died, or None (got away, unreachable)."""
    bot.new_messages()
    bot.attack(npc)
    if cant_reach(bot):
        # Behind a fence or a shut gate: the route planner opens gates on the way; else skip it a minute.
        reached = False
        if bot.travel(npc["x"], npc["z"], tolerance=1, timeout=30):
            bot.new_messages()
            bot.attack(npc)
            reached = not cant_reach(bot)
        if not reached:
            _unreachable[npc["index"]] = time.time() + 60
            return None
    last = {"at": (npc["x"], npc["z"]), "idle": None, "dropped": False}

    def gone():
        eat_if_hurt(bot)
        state = bot.state()
        alive = next((n for n in state["npcs"] if n["index"] == npc["index"]), None)
        if alive:
            last["at"] = (alive["x"], alive["z"])
        if alive is None or (alive.get("hp") or 0) <= 0:
            return True
        # User-reported (2026-11-12, Lumby Cow Killer standing among free cows): an attack that didn't stick (the
        # cow walked off, the click didn't land) left the bot waiting out the whole timeout. Not fighting it for
        # 3 seconds (not attacking, not walking, the cow not fighting back): give up and pick again.
        p = state["player"]
        if p.get("interacting") or p.get("moving") or alive.get("fightingMe"):
            last["idle"] = None
        elif last["idle"] is None:
            last["idle"] = time.time()
        elif time.time() - last["idle"] > 3:
            last["dropped"] = True
            return True
        return False

    return last["at"] if bot.wait_until(gone, timeout=timeout) and not last["dropped"] else None


_skip_piles = {}


def loot(bot, names, at, radius=3):
    """Pick up our own drops called one of `names` near `at` (they appear a tick or two after the kill)."""
    def here():
        return [g for g in (bot.state().get("groundItems") or []) if g.get("name") in names and g.get("mine", True)
                and _skip_piles.get((g["name"], g["x"], g["z"]), 0) < time.time()
                and abs(g["x"] - at[0]) <= radius and abs(g["z"] - at[1]) <= radius]

    bot.wait_until(lambda: here(), timeout=2)   # drops appear a tick or two after the kill
    for _ in range(6):
        items = here()
        if not items or bot.inv_full():
            return
        item = items[0]
        try:
            bot.take(item)
        except GatewayError:
            return
        key = (item["name"], item["x"], item["z"], item.get("count", 1))
        if not bot.wait_until(lambda: all((g["name"], g["x"], g["z"], g.get("count", 1)) != key for g in here()), timeout=6):
            _skip_piles[(item["name"], item["x"], item["z"])] = time.time() + 300
            return


def bury_bones(bot):
    bones = bot.inv_items("Bones")
    for n, b in enumerate(bones):
        bot.item_option(b, "Bury")
        if n < len(bones) - 1:
            bot.wait_ticks(2)   # the next one after this one's buried; none after the last (user-requested: no idling)


def make_x(bot, product, ticks=10):
    """Pick `product` in the Make-X menu (it makes as many as it can). True if the menu came up."""
    for _ in range(ticks):
        bot.wait_ticks(1)
        dialog = bot.dialog() or {}
        options = dialog.get("options") or []
        if dialog.get("interface") == "skillmulti" and options:
            index = next((i for i, o in enumerate(options) if o.lower() == product.lower()), None)
            if index is None:
                index = next((i for i, o in enumerate(options) if product.lower() in o.lower()), 0)
            bot.choose(index + 1)
            return True
    return False


def settle(bot, material, quiet=8, most=200):
    """Wait while the backpack's `material` keeps going down (a Make-X batch working through it)."""
    last, still = bot.inv_count(material), 0
    for _ in range(most):
        if not last or still >= quiet:
            return
        bot.wait_ticks(1)
        now = bot.inv_count(material)
        still = still + 1 if now == last else 0
        last = now


def open_pouches(bot):
    """Pickpocketing gives coin pouches (as in OSRS): open them for the coins."""
    pouch = next(iter(bot.inv_items("Coin pouch")), None)
    if pouch is None:
        return
    for option in ("Open-all", "Open"):
        try:
            bot.item_option(pouch, option)
            bot.wait_ticks(2)
            return
        except GatewayError:
            continue


# --- getting a new character going (user-requested: these scripts "just get the player going") -----------------
# A new character has the Tutorial Island kit (bronze sword, wooden shield, net, bucket, pot, bread) and no coins.

TOWN = (3222, 3218, 0)   # Lumbridge's courtyard: men and women to pickpocket
METALS = ["Bronze", "Iron", "Steel", "Black", "Mithril", "Adamant", "Rune", "Dragon"]
METAL_LEVEL = {"Bronze": 1, "Iron": 1, "Steel": 5, "Black": 10, "Mithril": 20, "Adamant": 30, "Rune": 40, "Dragon": 60}
WEAPON = re.compile(r"^(Bronze|Iron|Steel|Black|Mithril|Adamant|Rune|Dragon) "
                    r"(dagger|sword|scimitar|longsword|mace|battleaxe|warhammer|spear)$")
SHIELD = re.compile(r"^((Bronze|Iron|Steel|Black|Mithril|Adamant|Rune|Dragon) (sq shield|kiteshield|defender)|Wooden shield)$")
WEAPON_SLOT, SHIELD_SLOT = 3, 5


def worn(bot, slot):
    return next((i for i in bot.state().get("equipment") or [] if i and i.get("slot") == slot), None)


def _weapon_rank(bot, name):
    m = WEAPON.match(name or "")
    if not m or bot.level("attack") < METAL_LEVEL[m.group(1)]:
        return None
    return METALS.index(m.group(1))


def wield_best(bot):
    """Wield the best one-handed melee weapon carried (when it beats what's worn) and a shield when none is worn."""
    current = worn(bot, WEAPON_SLOT)
    have = _weapon_rank(bot, current["name"]) if current else -1
    if have is not None:   # wielding something else (a staff, a bow): leave it
        best = max(((_weapon_rank(bot, i["name"]), i) for i in bot.inventory()),
                   key=lambda ri: -1 if ri[0] is None else ri[0], default=(None, None))
        if best[0] is not None and best[0] > have:
            bot.log(f"Wielding {best[1]['name']}")
            try:
                bot.item_option(best[1], "Wield")
                bot.wait_ticks(2)
            except GatewayError:
                pass
    if worn(bot, SHIELD_SLOT) is None:
        shield = next((i for i in bot.inventory() if SHIELD.match(i["name"])), None)
        if shield:
            try:
                bot.item_option(shield, "Wear")
                bot.wait_ticks(2)
            except GatewayError:
                pass


def earn_coins(bot, wanted):
    """Pickpocket Lumbridge's men and women until `wanted` coins are carried (a new character has none)."""
    if bot.inv_count("Coins") >= wanted:
        return
    if len(bot.inventory()) >= 27:
        # No room for the loot (AIO bot, 2026-11-09: a backpack of rune essence, 500 tries of "Your inventory is
        # too full to hold any more loot"): bank the rest first.
        bot.log("Making room in the backpack for the coins")
        bank(bot, LUMBRIDGE_BANK, keep=["Coins", "Needle", "Thread", NET, *FOOD])
        bot.close_interface()
    bot.log(f"Pickpocketing men and women in Lumbridge for {wanted} coins")
    go(bot, TOWN, tolerance=3)
    for _ in range(400):
        open_pouches(bot)
        if bot.inv_count("Coins") >= wanted:
            return
        if not eat_if_hurt(bot) and hp(bot)[0] <= 2:
            bot.log("Hurt and no food: resting until hitpoints come back")
            bot.wait_until(lambda: hp(bot)[0] >= hp(bot)[1] * 0.7, timeout=600, poll=5)
        mark = min((n for n in bot.state()["npcs"] if n["name"] in ("Man", "Woman") and n["distance"] <= 14),
                   key=lambda n: n["distance"], default=None)
        if mark is None:
            bot.wait_ticks(3)
            continue
        bot.interact_npc(mark, "Pickpocket")
        bot.wait_ticks(4)   # the attempt, or the stun when caught
    open_pouches(bot)
    if bot.inv_count("Coins") < wanted:
        raise Stop(f"couldn't pickpocket {wanted} coins")


NET = "Small fishing net"
SWAMP = (3242, 3151, 0)      # the Lumbridge Swamp's fishing spots
TUTOR = (3245, 3156, 0)      # the Fishing tutor, who gives a small fishing net away


def get_net(bot, bank_at):
    """A small fishing net from the bank, else the Fishing tutor's free one."""
    bot.log("No small fishing net: looking in the bank")
    bank(bot, bank_at, keep=["Coins", *FOOD])   # room for it (and what's carried goes to the bank)
    if take(bot, NET, 1):
        bot.close_interface()
        return
    bot.close_interface()
    bot.log("No net in the bank either: asking the Fishing tutor in the Lumbridge Swamp")
    go(bot, TUTOR, tolerance=3)
    tutor = bot.find_npc("Fishing tutor")
    if tutor is None:
        raise Stop("No small fishing net and the Fishing tutor isn't there")
    bot.interact_npc(tutor, "Talk-to")
    talked = False
    for _ in range(40):
        if bot.inv_count(NET):
            break
        dialog = bot.dialog()
        if not dialog:
            if talked:
                break
            bot.wait_ticks(1)
            continue
        talked = True
        if dialog.get("options"):
            bot.choose(1)        # "Can you teach me the basics of fishing please?"
        else:
            bot.continue_dialog()
        bot.wait_ticks(1)
    bot.close_interface()
    if not bot.inv_count(NET):
        raise Stop("Couldn't get a small fishing net (buy one at Gerrant's in Port Sarim)")


# The net fishing spots' option: "Small Net" on this server (AIO bots 2026-11-09: looking for "Net" found no spot
# and the Fisher stood still), "Net" in some caches.
NET_OPS = ("Small Net", "Net")


_bad_spots = {}   # (x, z) -> until when a fishing spot is skipped ("I can't reach that!")


def net_spot(bot):
    """The nearest fishing spot with a net option that we could reach lately, and that option's name; (None, None)
    when none is in view."""
    now = time.time()
    for op in NET_OPS:
        spots = [n for n in bot.find_npcs("Fishing spot", op) if _bad_spots.get((n["x"], n["z"]), 0) < now]
        if spots:
            return min(spots, key=lambda n: n.get("distance", 0)), op
    return None, None


def net_fish(bot):
    """Net at the nearest reachable spot until the backpack is full or the spot moves on. AIO bots, 2026-11-09: the
    Lumbridge Swamp's nearest spot couldn't be reached from where they stood, and they tried it for 40 minutes
    ("I can't reach that!"). A spot that says so is skipped for 2 minutes. False when no spot is in view."""
    spot, op = net_spot(bot)
    if spot is None:
        return False
    bot.new_messages()
    bot.interact_npc(spot, op)
    if cant_reach(bot, 3):
        _bad_spots[(spot["x"], spot["z"])] = time.time() + 120
        return True
    bot.wait_until(lambda: bot.inv_full() or bot.idle(), timeout=90, poll=1.0)
    return True


def net_shrimps(bot, bank_at=LUMBRIDGE_BANK):
    """Fill the backpack with raw shrimps (and anchovies) in the Lumbridge Swamp."""
    if not bot.inv_count(NET):
        get_net(bot, bank_at)
    bot.log("Netting shrimps in the Lumbridge Swamp")
    for _ in range(200):
        if bot.inv_full():
            return
        if not near(bot, SWAMP, 10):
            go(bot, SWAMP, tolerance=3)
            continue
        if not net_fish(bot):
            bot.wait_ticks(3)


def need_coins(bot, wanted):
    """At least `wanted` coins carried: from the bank on this side of the Al Kharid gate, else (in Lumbridge)
    pickpocketed. A new character starts with none."""
    if bot.inv_count("Coins") >= wanted:
        return
    x, z, _ = bot.position
    east = in_al_kharid(x, z)
    go(bot, AL_KHARID_BANK if east else LUMBRIDGE_BANK, tolerance=3)
    if bot.open_bank():
        take(bot, "Coins", 100)
        bot.close_interface()
    if bot.inv_count("Coins") >= wanted:
        return
    if east and bot.inv_count("Coins") < 10:
        raise Stop("no coins in Al Kharid for the toll back")
    earn_coins(bot, wanted)


def server_stopping(bot):
    """True when the game isn't ticking normally (a restart under way, or it went down): the state can't be read, or
    its tick doesn't move by a few in 3 seconds (a restarted server counts from 0 again)."""
    def tick():
        return (bot.state() or {}).get("tick")
    try:
        first = tick()
        time.sleep(3)
        second = tick()
    except Exception:
        return True
    if first is None or second is None:
        return False
    return not 0 < second - first < 20


def main_loop(bot, round_fn, title):
    """Call round_fn() until it returns False. A Stop ends the script with its reason; other hiccups (a monster
    that vanished) are retried. AIO bots 2026-11-09: during a server restart every call failed with "No such bot",
    the script gave up and ended normally, so the website thought it had finished and never started it again.
    Now a lost connection, a Stop(retry=True) or errors that keep coming exit with code 1: the website and the
    hub start the script again once the server answers."""
    fails = 0
    while True:
        try:
            if round_fn() is False:
                return
            fails = 0
        except Stop as e:
            # A stop while the game server was shutting down (an update restart) isn't the script's: roope's Lumby
            # Cooker got 0 swordfish and "Couldn't open the bank" 20 s into the 07:54 restart (2026-12-17) and stayed
            # stopped, so he was logged out. It starts again once the server is back.
            if not e.retry and server_stopping(bot):
                bot.log(f"{title} stopped ({e}) while the game server was restarting: it starts again once it's back")
                sys.exit(1)
            bot.log(f"{title} stopped: {e}")
            if e.retry:
                sys.exit(1)
            return
        except GatewayError as e:
            if LOST.search(str(e)):
                bot.log(f"Lost the connection to the game server ({e}): {title} starts again once it's back")
                sys.exit(1)
            fails += 1
            bot.log(f"Hiccup ({e}); trying again")
            if fails >= 10:
                bot.log(f"{title} stopped: too many errors in a row; it starts again in a while")
                sys.exit(1)
            bot.wait_ticks(3)
