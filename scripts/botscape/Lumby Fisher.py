"""Lumby & Draynor Fisher: nets shrimps and anchovies at Draynor Village (banked at Draynor's bank) or in the
Lumbridge Swamp (banked at Lumbridge castle), or drops them for faster XP. No net? It takes one from the
bank, else the Fishing tutor in the swamp gives one away. A Bot Scape original from the vote shop.

    python "Lumby Fisher.py" <your character>                 with the options ticked
    python "Lumby Fisher.py" <your character> --draynor       fish at Draynor Village
    python "Lumby Fisher.py" <your character> --no-bank       drop the fish
    python "Lumby Fisher.py" <your character> --goal 30       stop at Fishing level 30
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
    # Off by default (user-reported 2026-11-09): Draynor's spots work, but the game client doesn't draw them yet.
    "draynor": ("Fish at Draynor Village (off: the Lumbridge Swamp)", False),
    "bank": ("Bank the fish (off: drop them)", True),
    "goal": ("Stop at this Fishing level (0 = keep going)", 0),
}

DRAYNOR = (3087, 3228, 0)    # the net fishing spots south of Draynor Village
SWAMP = L.SWAMP
RADIUS = 10
NET = L.NET
FISH = re.compile(r"^Raw (shrimps|anchovies)$")


def main(bot):
    options = script_options(OPTIONS)
    spot_area, bank_at = (DRAYNOR, L.DRAYNOR_BANK) if options["draynor"] else (SWAMP, L.LUMBRIDGE_BANK)
    where = "Draynor Village" if options["draynor"] else "the Lumbridge Swamp"
    start_xp = bot.xp("fishing")
    bot.log(f"Fisher: {where}, {'banking' if options['bank'] else 'dropping'} the fish, Fishing level {bot.level('fishing')}")
    trips = {"n": 0}

    def one_round():
        if options["goal"] and bot.level("fishing") >= options["goal"]:
            bot.log(f"Fishing level {bot.level('fishing')} reached")
            return False
        if not bot.inv_count(NET):
            L.get_net(bot, bank_at)
            return True
        if bot.inv_full():
            trips["n"] += 1
            if options["bank"]:
                bot.log(f"Banking {bot.inv_count(FISH)} fish (trip {trips['n']}, "
                        f"+{bot.xp('fishing') - start_xp:,.0f} Fishing XP this run)")
                L.bank(bot, bank_at, keep=[NET])
                bot.close_interface()
            else:
                for fish in bot.inv_items(FISH):
                    bot.drop(fish)
                    bot.wait_ticks(1)
            junk = [i for i in bot.inventory() if i["name"] != NET and not FISH.match(i["name"])]
            if bot.inv_full() and junk:   # dropping only fish can't make room: bank the rest once
                L.bank(bot, bank_at, keep=[NET])
                bot.close_interface()
            return True
        if not L.near(bot, spot_area, RADIUS):
            L.go(bot, spot_area, tolerance=3)
            return True
        if not L.net_fish(bot):
            bot.log("No reachable net fishing spot in view: waiting for one")
            bot.wait_ticks(5)
        return True

    L.main_loop(bot, one_round, "Fisher")


run(main)
