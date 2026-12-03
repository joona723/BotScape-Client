"""Lumby Thiever: pickpockets the men and women of Lumbridge for Thieving XP and coins, opens the coin pouches
and eats when hurt (food from the Lumbridge castle bank when the backpack has none). A Bot Scape original
from the vote shop.

    python "Lumby Thiever.py" <your character>                 with the options ticked
    python "Lumby Thiever.py" <your character> --goal 40       stop at Thieving level 40
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from botscape import run, script_options  # noqa: E402
from lib import lumby as L  # noqa: E402

ICON = "botscape"

OPTIONS = {
    "goal": ("Stop at this Thieving level (0 = keep going)", 0),
    "food": ("Take food from the bank when hurt and out of food", True),
}

TOWN = (3222, 3218, 0)   # Lumbridge's courtyard, in front of the castle
RADIUS = 14
MARKS = ("Man", "Woman")


def main(bot):
    options = script_options(OPTIONS)
    start_xp, start_coins = bot.xp("thieving"), bot.inv_count("Coins")
    tries = {"n": 0}
    bot.log(f"Thiever: Thieving level {bot.level('thieving')}" + (f", goal {options['goal']}" if options["goal"] else ""))

    def one_round():
        if options["goal"] and bot.level("thieving") >= options["goal"]:
            bot.log(f"Thieving level {bot.level('thieving')} reached")
            return False
        L.open_pouches(bot)
        if bot.inv_full():
            bot.log("Backpack full: banking all but the coins")
            L.bank(bot, L.LUMBRIDGE_BANK, keep=["Coins", *L.FOOD])
            bot.close_interface()
            return True
        if not L.eat_if_hurt(bot):
            # User-requested: food from the bank when it has some, else wait for the hitpoints to come back.
            # An empty bank isn't checked again for 10 minutes (no walk upstairs every time it gets hurt).
            if options["food"] and time.time() >= NO_FOOD["until"] and get_food(bot):
                return True
            # Back to 70% is enough: a failed pickpocket costs about 1 hitpoint, and waiting for all 10 kept the AIO
            # test bots standing still for hours a day (26 waits on one bot on 2026-11-10).
            level, base = L.hp(bot)
            resume = max(level + 1, -(-base * 7 // 10))
            bot.log(f"Hurt ({level}/{base} hitpoints) and no food: waiting until {resume}")
            bot.wait_until(lambda: L.hp(bot)[0] >= resume, timeout=900, poll=5)
            return True
        if not L.near(bot, TOWN, RADIUS):
            L.go(bot, TOWN, tolerance=3)
            return True
        mark = min((n for n in bot.state()["npcs"] if n["name"] in MARKS and n.get("ops") and "Pickpocket" in n["ops"]
                    and abs(n["x"] - TOWN[0]) <= RADIUS and abs(n["z"] - TOWN[1]) <= RADIUS),
                   key=lambda n: n["distance"], default=None)
        if mark is None:
            bot.wait_ticks(3)
            return True
        bot.interact_npc(mark, "Pickpocket")
        bot.wait_ticks(4)   # the attempt, or the stun when caught
        tries["n"] += 1
        if tries["n"] % 25 == 0:
            gained = bot.xp("thieving") - start_xp
            bot.log(f"+{gained:,.0f} Thieving XP, {bot.inv_count('Coins') - start_coins:,} coins this run "
                    f"(level {bot.level('thieving')})")
        return True

    L.main_loop(bot, one_round, "Thiever")


NO_FOOD = {"until": 0.0}   # the bank had no food: don't look again before this


def get_food(bot):
    """Ten food from the Lumbridge castle bank. False if the bank has none."""
    L.go(bot, L.LUMBRIDGE_BANK, tolerance=3)
    if not bot.open_bank():
        return False
    for name in L.FOOD:
        if L.banked(bot, name):
            L.take(bot, name, 10)
            bot.log(f"Took {bot.inv_count(name)} {name.lower()} from the bank")
            break
    bot.close_interface()
    if any(i["name"] in L.FOOD for i in bot.inventory()):
        return True
    bot.log("No food in the bank either")
    NO_FOOD["until"] = time.time() + 600
    return False


run(main)
