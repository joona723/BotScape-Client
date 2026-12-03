"""Lumby Cooker: cooks the raw food in your bank on the range in Lumbridge castle's kitchen, the best food for your
Cooking level first, and banks it upstairs. Needs Cook's Assistant done (the kitchen's range is only for those who
helped the Cook). Burnt food is dropped. No raw food left? It fishes like the Lumby Fisher (shrimps and anchovies in
the Lumbridge Swamp, a net from the bank or the Fishing tutor) until the backpack is full, then cooks that. A Bot
Scape original from the vote shop.

    python "Lumby Cooker.py" <your character>                 with the options ticked
    python "Lumby Cooker.py" <your character> --no-burnt      bank the burnt food too (don't drop it)
    python "Lumby Cooker.py" <your character> --goal 40       stop at Cooking level 40
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from botscape import run, script_options  # noqa: E402
from lib import lumby as L  # noqa: E402

ICON = "botscape"

OPTIONS = {
    "burnt": ("Drop burnt food", True),
    "goal": ("Stop at this Cooking level (0 = keep going)", 0),
}

KITCHEN = (3209, 3214, 0)   # Lumbridge castle's kitchen: its range is only for those who did Cook's Assistant
RANGE = re.compile(r"^(Cooking range|Range)$", re.I)
# Raw food -> Cooking level (https://oldschool.runescape.wiki/w/Cooking), best first.
FOODS = [("Raw shark", 80), ("Raw monkfish", 62), ("Raw swordfish", 45), ("Raw bass", 43), ("Raw lobster", 40),
         ("Raw tuna", 30), ("Raw salmon", 25), ("Raw pike", 20), ("Raw trout", 15), ("Raw herring", 5),
         ("Raw sardine", 1), ("Raw anchovies", 1), ("Raw shrimps", 1), ("Raw chicken", 1), ("Raw beef", 1),
         ("Raw rat meat", 1)]
BURNT = re.compile(r"^Burnt ")


def main(bot):
    options = script_options(OPTIONS)
    if (bot.quest("Cook's Assistant") or {}).get("status") != "done":
        bot.log("Lumby Cooker stopped: it needs Cook's Assistant (help the Cook in Lumbridge castle's kitchen first)")
        return
    start_xp = bot.xp("cooking")
    state = {"fails": 0}
    bot.log(f"Lumby Cooker: Cooking level {bot.level('cooking')}")

    def one_round():
        if options["goal"] and bot.level("cooking") >= options["goal"]:
            bot.log(f"Cooking level {bot.level('cooking')} reached")
            return False
        if state["fails"] >= 6:
            raise L.Stop("no cooking progress after several tries")
        raw = carried_raw(bot)
        if raw:
            before = bot.inv_count(raw)
            cook(bot, raw)
            state["fails"] = 0 if bot.inv_count(raw) < before else state["fails"] + 1
            if options["burnt"]:
                for burnt in bot.inv_items(BURNT):
                    bot.drop(burnt)
                    bot.wait_ticks(1)
            return True
        if not restock(bot):
            # User-requested 2026-11-19: no raw food never stops it (it used to, with the fishing option off): off to
            # fish like the Lumby Fisher, then back to the range with a full backpack.
            bot.log("No raw food to cook: fishing like the Lumby Fisher until the backpack is full")
            L.net_shrimps(bot)
        return True

    L.main_loop(bot, one_round, "Cooker")


def cookable(bot):
    return [name for name, level in FOODS if bot.level("cooking") >= level]


def carried_raw(bot):
    return next((name for name in cookable(bot) if bot.inv_count(name)), None)


def restock(bot):
    """Bank the backpack at Lumbridge castle and take out the best raw food we can cook. False if the bank has none."""
    # The fishing net goes in too (user-requested 2026-11-24): the backpack holds 28 raw food, not 27. Fishing takes it
    # back out of the bank when there's no raw food left (net_shrimps -> get_net).
    L.bank(bot, L.LUMBRIDGE_BANK)
    food = next((name for name in cookable(bot) if L.banked(bot, name)), None)
    if food:
        L.take(bot, food, "all")
        bot.log(f"Cooking {bot.inv_count(food)} {food[4:].lower()} (Cooking level {bot.level('cooking')})")
    bot.close_interface()
    return food is not None


def cook(bot, raw):
    L.go(bot, KITCHEN, tolerance=2)
    stove = bot.find_loc(RANGE)
    if stove is None:
        raise L.Stop("no range in Lumbridge castle's kitchen")
    # Right next to the range first (AIO bot, 2026-11-10: in the kitchen, but 2 minutes of no cooking and no reason).
    bot.travel(stove["x"], stove["z"], level=0, tolerance=1, timeout=30)
    before = bot.inv_count(raw)
    bot.new_messages()
    item = bot.inv_items(raw)[0]
    bot.use_on_loc(item, stove)
    if L.make_x(bot, raw[4:], ticks=12):
        L.settle(bot, raw, quiet=10)
    bot.close_interface()
    if bot.inv_count(raw) >= before:
        said = [m for m in bot.new_messages() if m.strip()]
        bot.log("Nothing got cooked" + (f": the game said \"{said[-1]}\"" if said else ""))


run(main)
