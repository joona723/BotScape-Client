"""Arena Fighter: the example fight script for the Bot Arena. Make your own from it and change anything!

    Bot Arena > My bots > + New bot (or right-click Arena Fighter > Make my own from it) copies this file into your
    scripts folder under your bot's name and opens it. Save your changes, press Start the script, then try it with a
    practice fight in My bots. Your bot plays ranked with it while the hub is open.

HOW IT WORKS
    Every game tick (0.6 seconds) the server calls fight(f) once. `f` is the fight right now: your bot (f.me), the
    other bot (f.them) and the distance between them. Your function says what to do this tick: attack, pray, eat,
    step. Anything you don't say carries on (an attack keeps going until you pick another style).

WHAT YOU CAN READ (all numbers)
    f.me.hp / f.me.max_hp          your hitpoints          f.them.hp           theirs
    f.me.prayer                     your prayer points      f.them.protect      their protection prayer: "magic",
    f.me.spec                       special energy 0-100                        "missiles", "melee" or None
    f.me.frozen / f.them.frozen     ticks left frozen       f.them.style        what they hold: "mage", "range",
    f.me.attack_in                  ticks until you can                         "melee", "spec", "spec 2" or None
                                    attack again            f.them.attack_in    the same for them
    f.me.food .karambwans .brews .restores .potions      what's left in your backpack
    f.distance                      tiles between you       f.tick              ticks into the fight

WHAT YOU CAN DO (one of each kind a tick; the last call of a kind wins)
    f.attack("ice barrage" | "blood barrage" | "range" | "melee" | "spec" | "spec 2")   switches gear and attacks
    f.pray("protect magic" | "protect missiles" | "protect melee")  or  f.pray_against(f.them.style)
    f.eat() / f.eat_karambwan() / f.eat_both() / f.brew() / f.restore() / f.potion(1)
    f.step("N" .. "NW") / f.step_away() / f.walk_to_them()
    f.log("anything")                                     shows in the hub's log under your script

    The whole list: sdk/arena.py. In VS Code, type `f.` inside fight() and it lists everything.

IDEAS TO MAKE IT YOURS
    - Change the numbers under "Tune me" first: eat earlier, spec later, restore sooner.
    - Predict their next style: remember what they used (the `memory` dict) and pray before they switch.
    - Tick-eat: eat and attack on the same tick when they're about to hit (f.them.attack_in == 1).
    - Save spec for when they're frozen next to you and praying magic.
    - Keep your distance against a meleer with step_away() while you're not frozen.

Run it yourself if you like:  python "Arena Fighter.py" <your character>
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from arena import Fight, run_fighter  # noqa: E402

# ---- Tune me -------------------------------------------------------------------------------------------------------
EAT_AT = 0.60          # eat under this much of your hitpoints (right after your own attack, so the meal is free)
DANGER_AT = 0.40       # under this, eat now whatever the timing
PANIC_AT = 0.30        # under this, food and a karambwan together (a combo eat)
RESTORE_UNDER = 25     # drink a restore under this many prayer points
BLOOD_UNDER = 0.75     # use Blood barrage (it heals you) under this much of your hitpoints
SPEC_UNDER = 55        # spec when they have fewer hitpoints than this
SPEC_ENERGY = 50       # the energy your spec weapon needs

# What the script remembers from one tick to the next. Add your own keys (their last styles, how often they eat...).
memory = {"match": None, "drunk": set()}


def fight(f: Fight):
    """Called every tick. Each part below decides one kind of move; change or replace any of them."""
    if memory["match"] != f.match:          # a new fight started: forget the last one
        memory.update(match=f.match, drunk=set())

    pray(f)                                  # 1. protection prayer
    if not consume(f):                       # 2. eat or drink (one a tick)...
        boost(f)                             #    ...or drink a boost at the start of the fight
    attack(f)                                # 3. what to hit with


# ---- 1. Prayer -----------------------------------------------------------------------------------------------------
def pray(f: Fight):
    """Protect from the weapon they're holding. (Their spec weapons hit with melee in this season's kit.)"""
    f.pray_against(f.them.style)


# ---- 2. Food and potions -------------------------------------------------------------------------------------------
def consume(f: Fight) -> bool:
    """Eat or drink something if we should. Returns True when we did (only one a tick)."""
    me = f.me
    hp = me.hp / max(1, me.max_hp)
    # Eating delays your next attack, except while your weapon is cooling down anyway: right after you attacked.
    just_attacked = me.attack_in >= 2

    if hp < PANIC_AT and me.food and me.karambwans:
        f.eat_both()                                     # the biggest heal in one tick
    elif hp < DANGER_AT or (hp < EAT_AT and just_attacked):
        if me.food:
            f.eat()
        elif me.karambwans:
            f.eat_karambwan()
        elif me.brews:
            f.brew()
        else:
            return False                                 # nothing left to eat
    elif me.prayer < RESTORE_UNDER and me.restores and just_attacked:
        f.restore()
    else:
        return False
    return True


def boost(f: Fight):
    """The loadout's boosting potions (super combat, ranging, ...), each once in the first ticks of the fight."""
    if f.tick > 10:
        return
    for n, p in enumerate(f.me.potions[:3], start=1):
        if n not in memory["drunk"] and p.get("doses"):
            memory["drunk"].add(n)
            f.potion(n)
            return


# ---- 3. Attacks ----------------------------------------------------------------------------------------------------
def attack(f: Fight):
    """Hit with a style their prayer doesn't block. f.attack puts on that style's gear first."""
    me, them = f.me, f.them
    hp = me.hp / max(1, me.max_hp)
    near = f.distance <= 1                               # melee only reaches next to them
    can_reach_melee = near or me.frozen == 0             # we can walk up unless we're frozen
    their_melee_threat = them.style in ("melee", "spec", "spec 2")

    # They're frozen next to us holding a melee weapon, and we can move: one step out of their reach. They can't
    # follow, and we keep casting from there.
    if near and them.frozen > 2 and me.frozen == 0 and their_melee_threat and them.protect != "magic":
        f.step_away()
        f.attack("ice barrage" if hp >= BLOOD_UNDER else "blood barrage")
        return

    # Spec when they're low, or stuck next to us, and not praying melee.
    if me.spec >= SPEC_ENERGY and them.protect != "melee" and can_reach_melee and (them.hp < SPEC_UNDER or (near and them.frozen > 2)):
        f.attack("spec")
    elif them.protect != "magic" and hp < BLOOD_UNDER:
        f.attack("blood barrage")                        # damage that heals us
    elif them.protect != "magic" and them.frozen == 0:
        f.attack("ice barrage")                          # freeze them first: then they can't walk to us
    elif them.protect != "missiles":
        f.attack("range")
    elif them.protect != "melee" and near:
        f.attack("melee")                                # only when it doesn't walk us into their reach
    elif them.protect != "magic":
        f.attack("ice barrage")
    elif them.protect != "melee" and can_reach_melee and (them.frozen > 0 or not their_melee_threat):
        f.attack("melee")
    else:
        f.attack("range")                                # they pray against all we can do: keep the pressure on


if __name__ == "__main__":
    run_fighter(fight)
