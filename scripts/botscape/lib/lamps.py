"""XP lamps (user-requested 2026-11-08): bots rub the lamps they carry on their slowest skills.

Two kinds of skill choice exist in the game:
  - chat options, four skills a page plus "More skills" (the quest lamps: rsmod LampSkills.kt, same order as
    PAGED below);
  - a list menu of the skills the lamp allows (the diary and Combat Achievement lamps: only skills at their
    level requirement are listed).
"""
import time

# LampSkills.kt's order: the page and slot a skill is on.
PAGED = ["Attack", "Strength", "Defence", "Ranged", "Prayer", "Magic", "Hitpoints", "Crafting", "Mining", "Smithing",
         "Fishing", "Cooking", "Firemaking", "Woodcutting", "Runecraft", "Agility", "Herblore", "Thieving",
         "Fletching", "Slayer", "Farming", "Construction", "Hunter"]

# The slow ones to put lamps into, best first when levels are equal.
SLOW = ["Agility", "Runecraft", "Herblore", "Construction", "Hunter", "Thieving", "Slayer", "Farming", "Prayer",
        "Mining", "Smithing", "Fishing", "Woodcutting", "Firemaking", "Crafting", "Fletching", "Cooking"]

def _level(levels, skill):
    return levels.get(skill) or levels.get("Runecrafting" if skill == "Runecraft" else skill) or 1


def pick(levels, allowed=None, minimum=1):
    """The slowest skill to train with a lamp: the lowest level among SLOW (that the lamp allows)."""
    options = [s for s in SLOW if (allowed is None or s in allowed) and _level(levels, s) >= minimum]
    return min(options, key=lambda s: (_level(levels, s), SLOW.index(s)), default=None)


def _wait_dialog(gw, ticks=6):
    for _ in range(ticks):
        gw.wait_ticks(1)
        d = gw.dialog()
        if d and d.get("options"):
            return d
    return None


def rub_all(gw, levels, say=print):
    """Rubs every xp lamp in the backpack (gw: the plain SDK bot). Returns how many were used."""
    used, minimum = 0, 1   # a lamp that refuses the skill (Defender of Varrock's needs 30) gets one more try at 30+
    for _ in range(10):
        lamp = next((i for i in gw.inventory() if i and "Rub" in (i.get("ops") or []) and "lamp" in i["name"].lower()
                     and not i.get("noted")), None)
        if not lamp:
            break
        before = len([i for i in gw.inventory() if i and i["id"] == lamp["id"]])
        gw.item_option(lamp, "Rub")
        d = _wait_dialog(gw)
        if not d:
            say(f"  {lamp['name']}: no skill choice came up")
            break
        options = d.get("options") or []
        if d.get("interface") == "menu":
            # A list of the skills it allows.
            names = [o.split(" (")[0] for o in options]
            skill = pick(levels, allowed=set(names))
            if skill is None:
                gw.close_interface()
                say(f"  {lamp['name']}: none of my slow skills qualifies")
                break
            gw.choose(names.index(skill) + 1)
        else:
            # Chat options, four a page: "More skills" until the page with the skill.
            skill = pick(levels, minimum=minimum)
            if skill is None:
                break
            page = PAGED.index(skill) // 4
            for _ in range(page):
                gw.choose(5)
                if not _wait_dialog(gw):
                    break
            gw.choose(PAGED.index(skill) % 4 + 1)
        time.sleep(1.5)
        after = len([i for i in gw.inventory() if i and i["id"] == lamp["id"]])
        if after >= before:
            gw.close_interface()
            if minimum == 1 and d.get("interface") != "menu":
                minimum = 30
                continue
            say(f"  {lamp['name']}: the lamp is still here (no {skill} xp?)")
            break
        say(f"  Rubbed {lamp['name'].lower()}: xp in {skill}")
        used, minimum = used + 1, 1
    return used
