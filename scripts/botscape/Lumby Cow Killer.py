"""Lumby Cow Killer: kills the cows in the field north-east of Lumbridge for Attack, Strength and Defence,
buries their bones for Prayer XP and banks the cowhides at Lumbridge castle (tan and craft them with the
Lumby Cowhide Crafter). A Bot Scape original from the vote shop.

    python "Lumby Cow Killer.py" <your character>                 with the options ticked
    python "Lumby Cow Killer.py" <your character> --no-hides      leave the cowhides on the ground
    python "Lumby Cow Killer.py" <your character> --kills 100     stop after 100 cows
    python "Lumby Cow Killer.py" <your character> --attack_goal 40 --strength_goal 40 --defence_goal 30
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from botscape import run, script_options  # noqa: E402
from lib import lumby as L  # noqa: E402

ICON = "botscape"

OPTIONS = {
    "hides": ("Pick up the cowhides and bank them", True),
    "bones": ("Bury the bones (Prayer XP)", True),
    "kills": ("Stop after this many cows (0 = keep going)", 0),
    "attack_goal": ("Attack goal (0 = don't train Attack)", 99),
    "strength_goal": ("Strength goal (0 = don't train Strength)", 99),
    "defence_goal": ("Defence goal (0 = don't train Defence)", 99),
}

FIELD = (3255, 3280, 0)   # the cow field north-east of Lumbridge, west of the Al Kharid fence
RADIUS = 14
COWS = ("Cow", "Cow calf")


def main(bot):
    options = script_options(OPTIONS)
    goals = L.goals_from(options)
    wanted = (["Cowhide"] if options["hides"] else []) + (["Bones"] if options["bones"] else [])
    bot.log("Cow killer: " + ", ".join(f"{k}={'on' if options[k] else 'off'}" for k in ("hides", "bones"))
            + (", goals: " + ", ".join(f"{s.title()} {l}" for s, l in goals.items()) if goals else ""))
    stats = {"kills": 0}
    L.wield_best(bot)
    if len(bot.inventory()) > 20:
        bank(bot)

    def one_round():
        if options["kills"] and stats["kills"] >= options["kills"]:
            bot.log(f"Done: {stats['kills']} cows killed")
            return False
        if goals and not L.train_toward(bot, goals):
            bot.log("Goals reached: " + ", ".join(f"{s.title()} {bot.level(s)}" for s in goals))
            return False
        if bot.inv_full():
            bank(bot)
            return True
        if not L.near(bot, FIELD, RADIUS + 4):
            bot.log("Walking to the cow field")
            L.go(bot, FIELD, tolerance=4)
            return True
        if not L.eat_if_hurt(bot, 0.35) and L.hp(bot)[0] <= 3:
            bot.log("Low on hitpoints and no food: resting a minute")
            bot.wait_ticks(100)
            return True
        if bot.player["interacting"]:
            bot.wait_ticks(1)
            return True
        cow = L.pick_target(bot, COWS, FIELD, RADIUS)
        if cow is None:
            bot.wait_ticks(1)   # look again next tick (user-requested 2026-11-12: no idling)
            return True
        died = L.fight(bot, cow)
        if died:
            stats["kills"] += 1
            if stats["kills"] % 10 == 0:
                bot.log(f"{stats['kills']} cows killed")
            if wanted:
                L.loot(bot, wanted, died)
            if options["bones"]:
                L.bury_bones(bot)
        return True

    L.main_loop(bot, one_round, "Cow killer")


def bank(bot):
    bot.log(f"Banking {bot.inv_count('Cowhide')} cowhides at Lumbridge castle")
    L.bank(bot, L.LUMBRIDGE_BANK, keep=L.FOOD)
    bot.close_interface()


run(main)
