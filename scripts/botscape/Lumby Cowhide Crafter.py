"""Lumby Cowhide Crafter: tans cowhides into leather at Ellis in Al Kharid and sews the leather into the best
leather armour for your Crafting level (gloves, boots, cowl, vambraces, body, chaps, coif), banking at Al
Kharid. Hides and leather come from your bank; when it has none, it kills the cows north-east of Lumbridge
for a backpack of hides. Needle and thread come from the bank or Dommik's crafting store. Needs some coins
(the toll gate is 10 gp, tanning 1 gp a hide). A Bot Scape original from the vote shop.

    python "Lumby Cowhide Crafter.py" <your character>                 with the options ticked
    python "Lumby Cowhide Crafter.py" <your character> --no-craft      only tan (bank the leather)
    python "Lumby Cowhide Crafter.py" <your character> --no-cows       don't kill cows, stop when the hides run out
    python "Lumby Cowhide Crafter.py" <your character> --goal 30       stop at Crafting level 30
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from botscape import run, script_options  # noqa: E402
from lib import lumby as L  # noqa: E402

ICON = "botscape"

OPTIONS = {
    "craft": ("Sew the leather into armour (off: only tan the hides)", True),
    "cows": ("Kill cows for hides when the bank has none", True),
    "goal": ("Stop at this Crafting level (0 = keep going)", 0),
}

ELLIS = (3274, 3192, 0)        # the tanner in Al Kharid
DOMMIK = (3322, 3194, 0)       # Dommik's crafting store: needles and thread
FIELD = (3255, 3280, 0)        # the cows north-east of Lumbridge
RADIUS = 14
KEEP = ["Coins", "Needle", "Thread"]
# The toll both ways (20), tanning a backpack of hides (up to 27) and a needle and thread at Dommik's. AIO bots,
# 2026-11-10: with 60 they tanned 27 hides and then had too little for the needle and thread.
COINS_FOR_A_TRIP = 150
# Leather armour (https://oldschool.runescape.wiki/w/Leather): one leather each, by Crafting level.
ARMOUR = [("Coif", 38), ("Leather chaps", 18), ("Leather body", 14), ("Leather vambraces", 11),
          ("Leather cowl", 9), ("Leather boots", 7), ("Leather gloves", 1)]


def main(bot):
    options = script_options(OPTIONS)
    start_xp = bot.xp("crafting")
    state = {"cows": False, "fails": 0}
    L.wield_best(bot)
    bot.log(f"Lumby Cowhide Crafter: craft={'on' if options['craft'] else 'off'}, "
            f"kill cows={'on' if options['cows'] else 'off'}, Crafting level {bot.level('crafting')}")

    def one_round():
        if options["goal"] and bot.level("crafting") >= options["goal"]:
            bot.log(f"Crafting level {bot.level('crafting')} reached")
            return False
        if state["fails"] >= 4:
            raise L.Stop("no progress after several tries")
        if state["cows"]:
            if bot.inv_full():
                state["cows"] = False
            else:
                kill_cow(bot)
                return True
        if options["craft"] and bot.inv_count("Leather") and bot.inv_count("Needle") and bot.inv_count("Thread"):
            before = bot.xp("crafting")
            craft(bot)
            if bot.xp("crafting") > before:
                state["fails"] = 0
                bot.log(f"Crafting level {bot.level('crafting')}, +{bot.xp('crafting') - start_xp:,.0f} XP this run")
            else:
                state["fails"] += 1
            return True
        if bot.inv_count("Cowhide"):
            hides = bot.inv_count("Cowhide")
            tan(bot)
            state["fails"] = 0 if bot.inv_count("Cowhide") < hides else state["fails"] + 1
            return True
        x, z, _ = bot.position
        if not L.in_al_kharid(x, z):
            L.need_coins(bot, COINS_FOR_A_TRIP)
        if not restock(bot, options):
            if not options["cows"]:
                raise L.Stop("no cowhides or leather left in the bank")
            bot.log("No cowhides or leather in the bank: killing cows for a backpack of hides")
            state["cows"] = True
        return True

    L.main_loop(bot, one_round, "Lumby Cowhide Crafter")
    bot.log(f"Done: +{bot.xp('crafting') - start_xp:,.0f} Crafting XP")


def restock(bot, options):
    """Bank the backpack at Al Kharid and take out leather (crafting) or hides. False if the bank has neither."""
    L.bank(bot, L.AL_KHARID_BANK, keep=KEEP)
    if bot.inv_count("Coins") < COINS_FOR_A_TRIP:
        L.take(bot, "Coins", "all")
    if bot.inv_count("Coins") < 10:
        bot.close_interface()
        raise L.Stop("no coins: the toll gate and tanning need some (10 gp + 1 gp a hide)")
    if options["craft"]:
        if not bot.inv_count("Needle"):
            L.take(bot, "Needle", 1)
        if not bot.inv_count("Thread"):
            L.take(bot, "Thread", "all")
        if L.banked(bot, "Leather"):
            L.take(bot, "Leather", "all")
            bot.close_interface()
            get_tools(bot)
            return True
    if L.banked(bot, "Cowhide"):
        L.take(bot, "Cowhide", "all")
        bot.close_interface()
        return True
    bot.close_interface()
    return False


def get_tools(bot):
    """A needle and thread from Dommik's crafting store when the bank had none."""
    missing = [t for t in ("Needle", "Thread") if not bot.inv_count(t)]
    if not missing:
        return
    bot.log(f"Buying {' and '.join(t.lower() for t in missing)} at Dommik's crafting store")
    L.go(bot, DOMMIK, tolerance=3)
    if not bot.open_shop("Dommik"):
        raise L.Stop("Dommik's crafting store didn't open")
    # What the coins pay for (AIO bots, 2026-11-09: after the toll and tanning a backpack of hides there wasn't enough
    # for 20 thread and the whole buy failed): the needle first, then as much thread as is left for, up to 20.
    stock = {i["name"]: i for i in (bot.shop() or {}).get("stock", [])}
    for tool in missing:
        item = stock.get(tool)
        if not item or not item.get("count"):
            bot.close_interface()
            raise L.Stop(f"Dommik is out of {tool.lower()}s right now", retry=True)
        price = max(1, int(item.get("price") or 1))
        amount = 1 if tool == "Needle" else min(20, bot.inv_count("Coins") // price, item["count"])
        if amount > 0:
            bot.buy(tool, amount)
            bot.wait_ticks(1)
    bot.close_interface()
    if not bot.inv_count("Needle") or not bot.inv_count("Thread"):
        raise L.Stop("not enough coins for a needle and thread (put some coins in the bank)")


def tan(bot):
    hides = bot.inv_count("Cowhide")
    if bot.inv_count("Coins") < hides:
        bot.log("Not enough coins to tan every hide: tanning what the coins pay for")
    bot.log(f"Tanning {hides} cowhides at Ellis")
    L.go(bot, ELLIS, tolerance=2)
    ellis = bot.find_npc("Ellis")
    if ellis is None:
        raise L.Stop("Ellis the tanner isn't in Al Kharid")
    bot.interact_npc(ellis, "Trade")
    if L.make_x(bot, "Leather"):
        L.settle(bot, "Cowhide")
    bot.close_interface()


def craft(bot):
    level = bot.level("crafting")
    product = next(name for name, needs in ARMOUR if level >= needs)
    bot.log(f"Sewing {bot.inv_count('Leather')} leather into {product.lower()}")
    needle, leather = bot.inv_items("Needle")[0], bot.inv_items("Leather")[0]
    bot.use_on_item(needle, leather)
    if L.make_x(bot, product):
        L.settle(bot, "Leather")
    bot.close_interface()


def kill_cow(bot):
    if not L.near(bot, FIELD, RADIUS + 4):
        bot.log("Walking to the cows north-east of Lumbridge")
        L.go(bot, FIELD, tolerance=4)
        return
    L.eat_if_hurt(bot, 0.35)
    if bot.player["interacting"]:
        bot.wait_ticks(1)
        return
    cow = L.pick_target(bot, ("Cow", "Cow calf"), FIELD, RADIUS)
    if cow is None:
        bot.wait_ticks(3)
        return
    died = L.fight(bot, cow)
    if died:
        L.loot(bot, ["Cowhide", "Bones"], died)
        L.bury_bones(bot)


run(main)
