"""Miner and Smelter: mines ore, smelts it into bars and banks them. A short script to copy and change!

It finds the rocks, the furnace and the bank by itself. Every function it uses is on the Functions tab.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from botscape import CantDo, run, script_options  # noqa: E402

OPTIONS = {
    "bars": ("Stop after this many bars", 100),
    "iron": ("Iron bars (off: bronze)", False),
}


def main(bot):
    options = script_options(OPTIONS)
    bar, ores = ("Iron bar", ["Iron ore"]) if options["iron"] else ("Bronze bar", ["Copper ore", "Tin ore"])
    made = 0
    try:
        while made < options["bars"]:
            left = options["bars"] - made
            room = 28 - len(bot.inventory()) + sum(bot.inv_count(o) for o in ores)
            for ore in ores:
                wanted = min(left * (2 if options["iron"] else 1), room // len(ores)) - bot.inv_count(ore)
                if wanted > 0:
                    bot.log(f"Mining {wanted} {ore}")
                    bot.gather(ore, wanted)
            made += bot.make(bar)                 # the furnace with the shortest walk, bank included
            bot.log(f"{made} bars so far")
            bot.bank_trip(keep=[re.compile("pickaxe")], come_back=False)
    except CantDo as why:                         # no pickaxe, a level too low, no way there
        bot.log(f"Stopped: {why}")


if __name__ == "__main__":
    run(main)
