"""Bank Organizer: sorts your whole bank into tabs. Edit GROUPS to make your own tabs!

Stand by a bank and press Run (or: python "Bank Organizer.py" <your character>). The first group becomes tab 1, the next
tab 2 and so on (9 at most); everything else stays in the main tab. An item goes to the first group that wants it.

Handy in your own scripts too (sdk/botscape.py): bot.bank_move(source_slot, target_slot), bot.bank_sort, bot.bank_new_tab,
bot.bank_move_to_tab, bot.bank_items, bot.bank_count, bot.bank_value, bot.withdraw_noted, bot.deposit_all_except.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from botscape import run, script_options  # noqa: E402

OPTIONS = {
    "value": ("Dearest items first (off: by name)", False),
    "tabs": ("Make tabs (off: only sort the tabs you have)", True),
}


def words(*names):
    """Items with one of these words in their name."""
    return re.compile(r"\b(" + "|".join(names) + r")\b", re.I)


# (what it is, what goes in it): exact names, words(...), or your own function of the item, or a list of those.
GROUPS = [
    ("Money and runes", ["Coins", "Platinum token", re.compile(r" rune$", re.I)]),
    ("Potions", re.compile(r"\((1|2|3|4)\)$")),
    ("Food", lambda item: "Eat" in (item.get("ops") or [])),
    ("Things to wear", lambda item: any(op in ("Wear", "Wield", "Equip") for op in item.get("ops") or [])),
    ("Ores, bars and gems", words("ore", "bar", "coal", "clay", "uncut", "sapphire", "emerald", "ruby", "diamond")),
    ("Logs and planks", words("logs", "plank", "planks")),
    ("Herbs and seeds", words("grimy", "herb", "seed", "seeds", "leaf", "weed", "sapling")),
    ("Raw food", re.compile(r"^raw ", re.I)),
]


def main(bot):
    options = script_options(OPTIONS)
    order = "value" if options["value"] else "name"
    if not bot.open_bank():
        bot.log("Couldn't open the bank: stand next to one and try again")
        return
    bot.log(f"{len(bot.bank_items())} kinds of items worth {bot.bank_value():,} coins")
    if options["tabs"]:
        tabs = bot.bank_organize([wants for _name, wants in GROUPS], sort=order)
        bot.log("Done: " + ", ".join(f"{'main tab' if tab == 0 else f'tab {tab}'} {count}" for tab, count in tabs.items()))
    elif bot.bank_sort(order):
        bot.log("Done: every tab is sorted")
    else:
        bot.log("The bank kept changing (is a group member using it?): try again")
    bot.close_bank()


run(main)
