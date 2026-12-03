"""The backpack cleanup before banking (user-requested 2026-12-01: "a universal InventoryCleanup ... use it on every
script that does banking"; thiccrick's Lumby Cooker carried a coin pouch). The Python twin of the server bots'
InventoryCleanup.kt: lib/lumby.py's bank() and lib/core.py's deposit_all_except() run it, so every script that banks
gets it.

  - xp lamps are rubbed (into the script's own skill when it's one a lamp takes, else the slowest: lib/lamps.py);
  - coin pouches (anything with "Open-all") are opened: the coins then go in the bank with the rest, unless the script
    keeps coins for what it's doing.
"""
from lib import lamps

SKILLS = lamps.PAGED


def clean(gw, skill=None, say=print):
    """Rubs the lamps and opens the pouches carried (gw: the plain SDK bot). True if it did anything."""
    did = False
    for _ in range(10):
        pouch = next((i for i in gw.inventory() if i and "Open-all" in (i.get("ops") or []) and not i.get("noted")), None)
        if not pouch:
            break
        gw.item_option(pouch, "Open-all")
        gw.wait_ticks(2)
        did = True
    if any(i and "Rub" in (i.get("ops") or []) and "lamp" in i["name"].lower() and not i.get("noted")
           for i in gw.inventory()):
        try:
            stats = gw.stats()
            levels = {s: (stats.get(s.lower()) or {}).get("base", 1) for s in SKILLS}
            if skill in lamps.SLOW:
                levels = {s: (1 if s == skill else 99) for s in SKILLS}   # lamps.pick takes the lowest: this one
            if lamps.rub_all(gw, levels, say):
                did = True
        except Exception as problem:  # noqa: BLE001 - a lamp is never worth stopping a script for
            say(f"  Cleanup: couldn't rub the lamp ({problem})")
    return did
