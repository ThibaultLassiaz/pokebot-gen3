"""
The glass workshop on Route 113 (R/S/E): collecting volcanic ash with the Soot Sack, and having the
glassblower turn it into a flute or a piece of furniture.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Generator

from modules.context import context
from modules.debug import debug
from modules.gui.multi_select_window import Selection, ask_for_choice_scroll, ask_for_number
from modules.items import get_item_bag, get_item_by_name
from modules.map_data import MapRSE
from modules.memory import get_event_var, get_save_block, read_symbol
from modules.modes import BotModeError
from modules.player import player_avatar_is_controllable
from modules.runtime import get_sprites_path
from modules.tasks import get_global_script_context, get_task, is_waiting_for_input, task_is_active
from .sleep import wait_for_n_frames
from .tasks_scripts import wait_for_no_script_to_run, wait_for_yes_no_question
from .walking import (
    ensure_facing_direction,
    follow_path,
    navigate_to,
    wait_for_player_avatar_to_be_controllable,
    walk_one_tile,
)

# The ash counter of the Soot Sack stops there
MAX_ASHES = 9999

# A stack of items in the bag holds up to this many (R/S/E)
BAG_STACK_SIZE = 99

# What the bot asks for at most in one go: one stack of flutes
MAX_QUANTITY = 99

# `VAR_GLASS_WORKSHOP_STATE`: 2 once the player has come back into the workshop with the Soot Sack, which is when the
# glassblower makes items; 10 and above while an item he made is waiting because the bag (or the PC) was full.
STATE_READY = 2
STATE_ITEM_WAITING = 10


@dataclass(frozen=True)
class GlassItem:
    name: str
    # Ashes it costs
    price: int
    # Its row in the glassblower's menu
    menu_index: int
    # Pretty Chair and Pretty Desk are decorations, which go to the PC instead of the bag
    decoration_id: int | None = None
    # Where the save game keeps decorations of that kind: offsets of a 10-slot array in save block 1 (R/S, Emerald)
    decoration_offsets: tuple[int, int] | None = None

    @property
    def is_decoration(self) -> bool:
        return self.decoration_id is not None

    @property
    def sprite(self) -> Path:
        if self.is_decoration:
            return get_sprites_path() / "other" / f"{self.name}.png"
        return get_sprites_path() / "items" / f"{self.name}.png"

    @property
    def plural(self) -> str:
        return f"{self.name}s"

    def count_owned(self) -> int:
        """How many the player has: in the bag for flutes, in the PC's decorations for furniture."""
        if self.is_decoration:
            return _decoration_slots(self).count(self.decoration_id)
        return get_item_bag().quantity_of(get_item_by_name(self.name))

    def room_for_more(self) -> int:
        """How many more the player can receive before the bag (or the PC's decoration storage) is full."""
        if self.is_decoration:
            return _decoration_slots(self).count(0)

        bag = get_item_bag()
        item = get_item_by_name(self.name)
        pocket = bag.pocket_for(item)
        room = sum(BAG_STACK_SIZE - slot.quantity for slot in pocket if slot.item == item)
        # Once its stacks are full, an item takes a new slot
        room += (bag.items_size - len(pocket)) * BAG_STACK_SIZE
        return room


# In the order of the glassblower's menu
GLASS_ITEMS = (
    GlassItem("Blue Flute", 250, 0),
    GlassItem("Yellow Flute", 500, 1),
    GlassItem("Red Flute", 500, 2),
    GlassItem("White Flute", 1000, 3),
    GlassItem("Black Flute", 1000, 4),
    GlassItem("Pretty Chair", 6000, 5, decoration_id=13, decoration_offsets=(0x26AA, 0x273E)),
    GlassItem("Pretty Desk", 8000, 6, decoration_id=6, decoration_offsets=(0x26A0, 0x2734)),
)

ASHES_ONLY_LABEL = "Ashes only\n(no item)"


@dataclass(frozen=True)
class GlassWorkshopGoal:
    # None to only collect ashes
    item: GlassItem | None
    # How many items to get, or (ashes only) how many ashes the Soot Sack should hold
    quantity: int

    @property
    def ashes_needed(self) -> int:
        """Ashes to have before the next visit to the glassblower."""
        if self.item is None:
            return self.quantity
        # Ashes stop at 9999, so a big order is collected and made in several rounds
        return self.item.price * min(self.quantity, MAX_ASHES // self.item.price)

    @property
    def total_ashes(self) -> int:
        """Ashes the whole order costs, over every round."""
        if self.item is None:
            return self.quantity
        return self.item.price * self.quantity

    def describe(self) -> str:
        if self.item is None:
            return f"{self.quantity} ashes"
        return f"{self.quantity} {self.item.name if self.quantity == 1 else self.item.plural}"


def get_ashes() -> int:
    return get_event_var("ASH_GATHER_COUNT")


def _decoration_slots(item: GlassItem) -> bytes:
    offset = item.decoration_offsets[0] if context.rom.is_rs else item.decoration_offsets[1]
    return get_save_block(1, offset, 10)


def waiting_glass_item() -> GlassItem | None:
    """The item the glassblower made earlier and still holds, because the bag (or the PC) was full then."""
    state = get_event_var("GLASS_WORKSHOP_STATE")
    if state < STATE_ITEM_WAITING:
        return None
    index = state - STATE_ITEM_WAITING
    return GLASS_ITEMS[index] if index < len(GLASS_ITEMS) else None


def ask_for_glass_workshop_goal() -> GlassWorkshopGoal | None:
    """
    Asks which item the glassblower should make and how many, or how many ashes to collect.
    Items the bag (or the PC) has no room for can't be chosen. Call `pick_up_waiting_glass_item()` first: while he
    still holds an item there is no room for, he makes nothing else.
    :return: The goal, or None if a window was closed.
    """
    ashes = get_ashes()
    waiting = waiting_glass_item()
    choices = []
    for item in GLASS_ITEMS:
        if item.room_for_more() > 0 and waiting is None:
            choices.append(Selection(f"{item.name}\n{item.price} ashes", item.sprite))
        elif item.room_for_more() > 0:
            choices.append(Selection(f"{item.name}\n{waiting.name} waiting", item.sprite, button_enable=False))
        else:
            where = "PC" if item.is_decoration else "Bag"
            choices.append(Selection(f"{item.name}\n{where} full", item.sprite, button_enable=False))
    choices.append(Selection(ASHES_ONLY_LABEL, get_sprites_path() / "items" / "Soot Sack.png", ashes < MAX_ASHES))

    choice = ask_for_choice_scroll(
        choices,
        window_title=f"What should the glassblower make? (Soot Sack: {ashes} ashes)",
        options_per_row=4,
        # Tall enough for the two lines of each label
        button_height=200,
        visible_rows=2,
    )
    if not isinstance(choice, str):
        return None

    # The console (headless mode) lists the options that can't be chosen too
    if choice == ASHES_ONLY_LABEL:
        if ashes >= MAX_ASHES:
            return None
        target = ask_for_number(
            "How many ashes should the Soot Sack hold?",
            minimum=ashes + 1,
            maximum=MAX_ASHES,
            # 1000 ashes make a White Flute
            default=1000 if ashes < 1000 else min(MAX_ASHES, ashes + 1000),
            window_title="Collect ashes",
            sprite=get_sprites_path() / "items" / "Soot Sack.png",
            describe=lambda number: f"{number - ashes} ashes still to collect",
        )
        return GlassWorkshopGoal(None, target) if isinstance(target, int) else None

    item = next((item for item in GLASS_ITEMS if choice.startswith(f"{item.name}\n")), None)
    if item is None or item.room_for_more() == 0 or waiting is not None:
        return None

    def describe(number: int) -> str:
        total = number * item.price
        still_to_collect = max(0, total - ashes)
        return f"{total} ashes ({still_to_collect} still to collect)"

    quantity = ask_for_number(
        f"How many {item.plural} should the glassblower make?",
        minimum=1,
        maximum=min(MAX_QUANTITY, item.room_for_more()),
        default=1,
        window_title=item.name,
        sprite=item.sprite,
        describe=describe,
    )
    return GlassWorkshopGoal(item, quantity) if isinstance(quantity, int) else None


@debug.track
def collect_ashes(target: int, message_prefix: str = "Collecting ashes") -> Generator:
    """
    Walks the ash-covered grass of Route 113 until the Soot Sack holds `target` ashes, and ends back in the workshop.
    Each lap collects 100 ashes (Emerald) or 101 (R/S), then goes in and out of the workshop, which makes the ash
    fall again.
    """
    target = min(target, MAX_ASHES)
    if get_ashes() >= target:
        return

    # glass workshop exit
    yield from navigate_to(MapRSE.ROUTE113_GLASS_WORKSHOP, (3, 8))
    while get_ashes() < target:
        context.message = f"{message_prefix}... ({get_ashes()}/{target})"
        yield from walk_one_tile("Down")
        yield from navigate_to(MapRSE.ROUTE113, (32, 11))
        yield from follow_path(
            [
                # first grass patch - 29 ashes
                (32, 11),
                (28, 11),
                (28, 9),
                (27, 9),
                (27, 13),
                (26, 13),
                (26, 14),
                (31, 14),
                (31, 13),
                (28, 13),
                (28, 12),
                (32, 12),
                (32, 13),
                (35, 13),
                # second grass patch - 71 ashes (E) / 72 ashes (RS)
                (35, 8),
                (37, 8),
                (37, 7),
                (42, 7),
                (42, 6),
                (44, 6),
                (44, 5),
                (47, 5),
                (47, 3),
                (52, 3),
                (52, 5),
                (54, 5),
                (54, 4),
                (53, 4),
                (53, 3),
                (54, 3),
                (54, 2),
                (42, 2),
                (42, 3),
                (46, 3),
                (46, 4),
                (43, 4),
                (43, 5),
                (42, 5),
                (42, 4),
                (37, 4),
                (37, 5),
                (41, 5),
                (41, 6),
                (36, 6),
                (36, 7),
                (35, 7),
            ]
        )
        # re-enter glass shop and exit to refresh ashes
        yield from navigate_to(MapRSE.ROUTE113, (33, 5))


def _glass_menu_is_open() -> bool:
    if context.rom.is_emerald:
        # Emerald shows the items in a scrolling list
        return task_is_active("ListMenuDummyTask")
    return task_is_active("sub_810F118")


def _glass_menu_cursor() -> int:
    if context.rom.is_emerald:
        list_menu = get_task("ListMenuDummyTask")
        # scroll offset + selected row
        return list_menu.data_value(12) + list_menu.data_value(13)
    return read_symbol("gUnknown_0203925B")[0]


@debug.track
def _talk_to_glassblower() -> Generator:
    yield from navigate_to(MapRSE.ROUTE113_GLASS_WORKSHOP, (2, 4))
    yield from ensure_facing_direction("Up")
    while not get_global_script_context().is_active:
        context.emulator.press_button("A")
        yield


@debug.track
def _wait_for_glassblower_to_finish() -> Generator:
    # His script doesn't freeze the player, who counts as controllable while it runs: this waits for the script itself
    yield from wait_for_no_script_to_run("B")
    yield from wait_for_player_avatar_to_be_controllable()


@debug.track
def _choose_in_glass_menu(index: int) -> Generator:
    attempts = 0
    while _glass_menu_is_open():
        cursor = _glass_menu_cursor()
        if cursor == index:
            context.emulator.press_button("A")
        else:
            context.emulator.press_button("Down" if cursor < index else "Up")
        attempts += 1
        if attempts > 50:
            raise BotModeError("Could not pick the item in the glassblower's menu.")
        yield from wait_for_n_frames(3)


@debug.track
def _leave_and_reenter_workshop() -> Generator:
    yield from navigate_to(MapRSE.ROUTE113_GLASS_WORKSHOP, (3, 8))
    yield from walk_one_tile("Down")
    yield from navigate_to(MapRSE.ROUTE113, (33, 5))


@debug.track
def pick_up_waiting_glass_item() -> Generator:
    """
    Picks up the item the glassblower still holds from an earlier visit, if there is room for it now. Done before
    asking what to make, so that the room the choice window counts is what is left once he has given it.
    """
    item = waiting_glass_item()
    if item is None or item.room_for_more() == 0:
        return
    context.message = f"Picking up the {item.name} the glassblower made earlier..."
    yield from _talk_to_glassblower()
    yield from _wait_for_glassblower_to_finish()
    if waiting_glass_item() is not None:
        raise BotModeError(f"Could not pick up the {item.name} the glassblower made earlier.")


@debug.track
def _get_glassblower_ready() -> Generator:
    state = get_event_var("GLASS_WORKSHOP_STATE")

    if state >= STATE_ITEM_WAITING:
        # He made an item earlier but the bag (or the PC) was full: talking to him gives it first
        context.message = "Picking up the item the glassblower made earlier..."
        yield from _talk_to_glassblower()
        yield from _wait_for_glassblower_to_finish()
        if get_event_var("GLASS_WORKSHOP_STATE") >= STATE_ITEM_WAITING:
            raise BotModeError(
                "The glassblower still has an item for you, but there is no room for it. Make room in your bag "
                "(or your PC's decorations) and start the mode again."
            )
        state = get_event_var("GLASS_WORKSHOP_STATE")

    if state < STATE_READY:
        # He only makes items once you have come back into the workshop with the Soot Sack
        if state == 0:
            yield from _talk_to_glassblower()
            yield from _wait_for_glassblower_to_finish()
        yield from _leave_and_reenter_workshop()
        if get_event_var("GLASS_WORKSHOP_STATE") != STATE_READY:
            raise BotModeError("The glassblower isn't ready to make glass items.")


@debug.track
def make_glass_item(item: GlassItem) -> Generator:
    """
    Talks to the glassblower and has him make one `item`. The Soot Sack must hold enough ashes, and the bag (or the
    PC) must have room for it.
    """
    yield from _get_glassblower_ready()

    ashes_before = get_ashes()
    owned_before = item.count_owned()
    if ashes_before < item.price:
        raise BotModeError(f"Not enough ashes for a {item.name}: {ashes_before}/{item.price}.")
    if item.room_for_more() < 1:
        raise BotModeError(f"There is no room for a {item.name}.")

    context.message = f"Asking the glassblower for a {item.name}..."
    yield from _talk_to_glassblower()

    # "Have you collected ashes? Let me see." then "Which one would you like?"
    while not _glass_menu_is_open():
        if is_waiting_for_input():
            context.emulator.press_button("A")
        elif not get_global_script_context().is_active and player_avatar_is_controllable():
            raise BotModeError("The glassblower didn't offer to make anything.")
        yield

    yield from _choose_in_glass_menu(item.menu_index)
    # "A WHITE FLUTE? Is that the one for you?"
    yield from wait_for_yes_no_question("Yes")
    # "I'll make you one", then he gives it
    yield from _wait_for_glassblower_to_finish()

    if get_event_var("GLASS_WORKSHOP_STATE") >= STATE_ITEM_WAITING:
        where = "PC's decorations" if item.is_decoration else "bag"
        raise BotModeError(
            f"The glassblower made a {item.name}, but your {where} had no room for it. Make room and talk to him."
        )
    if item.count_owned() != owned_before + 1 or get_ashes() != ashes_before - item.price:
        raise BotModeError(f"Getting a {item.name} from the glassblower didn't go as planned.")


@debug.track
def work_for_glass_workshop_goal(goal: GlassWorkshopGoal) -> Generator:
    """Collects ashes and has the glassblower make items until the goal is reached."""
    if goal.item is None:
        yield from collect_ashes(goal.quantity)
        context.message = f"Collected {get_ashes()} ashes!"
        return

    # An item he still holds, or him not being ready yet, is dealt with before the bot spends time collecting ashes
    yield from _get_glassblower_ready()

    item = goal.item
    made = 0
    while made < goal.quantity:
        remaining = goal.quantity - made
        target = item.price * min(remaining, MAX_ASHES // item.price)
        yield from collect_ashes(target, f"Collecting ashes for {GlassWorkshopGoal(item, remaining).describe()}")
        while made < goal.quantity and get_ashes() >= item.price:
            context.message = f"Asking the glassblower for a {item.name} ({made + 1}/{goal.quantity})..."
            yield from make_glass_item(item)
            made += 1

    context.message = f"The glassblower made {goal.describe()}! {get_ashes()} ashes left in the Soot Sack."
