"""Monster Fighter: fights a monster, eats, takes the loot and goes to the bank when the backpack is full.

Change MONSTER, LOOT and FOOD below. Every function it uses is on the Functions tab.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from botscape import CantDo, run, script_options  # noqa: E402

MONSTER = "Cow"
LOOT = ["Cowhide"]       # or a number: 500 takes anything worth 500 coins or more
FOOD = "Lobster"

OPTIONS = {
    "kills": ("Stop after this many kills", 50),
    "food": ("Food to take each trip", 5),
}


def main(bot):
    options = script_options(OPTIONS)
    done = 0
    try:
        while done < options["kills"]:
            done += bot.fight(MONSTER, kills=options["kills"] - done, loot=LOOT, eat_at=50)
            bot.log(f"{done} kills")
            if done < options["kills"] or bot.inv_full():
                short = bot.bank_trip(take={FOOD: options["food"]}, come_back=False)
                if short and bot.hp_percent() < 50:
                    bot.log(f"No {FOOD} left in the bank and hurt: stopping")
                    return
    except CantDo as why:
        bot.log(f"Stopped: {why}")


if __name__ == "__main__":
    run(main)
