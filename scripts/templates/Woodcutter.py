"""Woodcutter: chops the best trees for your level and banks the logs.

Every function it uses is on the Functions tab.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from botscape import CantDo, run, script_options  # noqa: E402

TREES = [(1, "Logs"), (15, "Oak logs"), (30, "Willow logs"), (60, "Yew logs")]

OPTIONS = {"logs": ("Stop after this many logs", 500)}


def main(bot):
    options = script_options(OPTIONS)
    got = 0
    try:
        while got < options["logs"]:
            level = bot.level("woodcutting")
            logs = [name for needs, name in TREES if level >= needs][-1]
            # Until enough, or until a level opens a better tree.
            got += bot.gather(logs, options["logs"] - got, when_full="bank",
                              stop_when=lambda: any(level < needs <= bot.level("woodcutting") for needs, _ in TREES))
            bot.log(f"{got} logs so far")
    except CantDo as why:
        bot.log(f"Stopped: {why}")


if __name__ == "__main__":
    run(main)
