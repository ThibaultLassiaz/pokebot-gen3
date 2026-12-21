import unittest
from pathlib import Path
from typing import Generator

from tests.utility import (
    BotTestCase,
    choose_option,
    master_test_states,
    mocked_ask_for_choice_scroll,
    mocked_ask_for_number,
    set_next_number,
    use_unique_rng_values,
    with_frame_timeout,
    with_master_test_states,
    with_save_state,
)

# Like 'Sky Pillar puzzle complete!'
SUCCESS_MESSAGE = r"puzzle complete!"

# Glass Workshop states: the player stands inside the workshop with the Soot Sack
GLASS_WORKSHOP = "Puzzle-WhiteFlute.ss1"

# The flutes first: most players come for one
PREFERRED_GLASS_ITEMS = (
    "White Flute",
    "Black Flute",
    "Blue Flute",
    "Yellow Flute",
    "Red Flute",
    "Pretty Chair",
    "Pretty Desk",
)

# What a desk and a chair can be in the PC's decorations (DECOR_SMALL_DESK to DECOR_HARD_CHAIR)
DESKS = range(1, 10)
CHAIRS = range(10, 19)


def with_english_states(*games: str):
    """The English Glass Workshop states of these games, for tests about the bot's logic rather than a language."""
    states = [
        state
        for state in master_test_states(GLASS_WORKSHOP)
        if Path(state).parts[-4] == "USA_EUR" and Path(state).parts[-3] in games
    ]
    if len(states) == 0:
        return unittest.skip("No English Glass Workshop state (needs the Master Tests, in English)")
    return with_save_state(states)


class TestPuzzleSolver(BotTestCase):
    def run_puzzle_solver(self) -> Generator:
        """Runs the mode until it switches to Manual, which it does once the puzzle (or the goal) is done."""
        from modules.context import context
        from modules.modes.puzzle_solver import PuzzleSolverMode

        if not PuzzleSolverMode.is_selectable():
            self.fail("The mode can't be selected in this state.")
        use_unique_rng_values()

        # Wild Pokémon met on the way don't end the test: the bot fights or runs from them and goes on.
        self.bot_mode.allow_ending_on_manual_mode = True
        mode = PuzzleSolverMode()
        self.bot_mode.forward_hooks_to(mode)
        for _ in mode.run():
            if context.bot_mode == "Manual":
                break
            yield

    def stopped_for_a_shiny(self) -> bool:
        last_encounter = self.stats.last_encounter
        return last_encounter is not None and last_encounter.is_shiny

    def first_glass_item_with_room(self):
        from modules.modes.util.glass_workshop import GLASS_ITEMS

        for name in PREFERRED_GLASS_ITEMS:
            item = next(item for item in GLASS_ITEMS if item.name == name)
            if item.room_for_more() > 0:
                return item
        self.fail("Neither the bag nor the PC has room for anything the glassblower makes.")

    @with_master_test_states("Puzzle-*.ss1", exclude=(GLASS_WORKSHOP,))
    @with_frame_timeout(60000)
    def test_it_solves_the_puzzle_in_all_languages(self):
        from modules.context import context

        # Puzzles end in Manual mode with a success message
        yield from self.run_puzzle_solver()
        if self.stopped_for_a_shiny():
            # Stopping for a shiny is the expected behaviour
            return
        self.assertRegex(context.message, SUCCESS_MESSAGE)

    @with_master_test_states(GLASS_WORKSHOP)
    @with_frame_timeout(100)
    def test_it_only_offers_glass_items_there_is_room_for_in_all_languages(self):
        from modules.items import get_item_bag, get_item_by_name
        from modules.modes.util.glass_workshop import GLASS_ITEMS, ask_for_glass_workshop_goal, _decoration_slots

        mocked_ask_for_choice_scroll.side_effect = None
        mocked_ask_for_choice_scroll.return_value = None
        self.assertIsNone(ask_for_glass_workshop_goal(), "Closing the window should choose nothing")

        choices = mocked_ask_for_choice_scroll.call_args.args[0]
        self.assertEqual(len(GLASS_ITEMS) + 1, len(choices))
        bag = get_item_bag()
        for item, choice in zip(GLASS_ITEMS, choices):
            self.assertTrue(choice.button_label.startswith(item.name), choice.button_label)
            self.assertTrue(item.sprite.is_file(), f"Missing sprite: {item.sprite}")
            if item.is_decoration:
                slots = _decoration_slots(item)
                # Checks where the save game keeps decorations, in this game and language
                allowed = DESKS if item.name == "Pretty Desk" else CHAIRS
                self.assertTrue(all(slot == 0 or slot in allowed for slot in slots), f"{item.name}: {list(slots)}")
                has_room = 0 in slots
            else:
                has_room = bag.has_space_for(get_item_by_name(item.name))
            self.assertEqual(has_room, choice.button_enable, choice.button_label)

        # The console (headless mode) lists the options that can't be chosen too: picking one chooses nothing
        for choice in choices:
            if not choice.button_enable:
                mocked_ask_for_choice_scroll.return_value = choice.button_label
                self.assertIsNone(ask_for_glass_workshop_goal(), choice.button_label)
        yield

    @with_master_test_states(GLASS_WORKSHOP)
    @with_frame_timeout(25000)
    def test_the_glassblower_makes_the_chosen_item_in_all_languages(self):
        from modules.context import context
        from modules.memory import get_event_var, set_event_var
        from modules.modes.util.glass_workshop import get_ashes

        item = self.first_glass_item_with_room()
        # One lap of the ash-covered grass (about 100 ashes) is left to collect
        set_event_var("ASH_GATHER_COUNT", item.price - 50)
        owned = item.count_owned()
        choose_option(item.name)
        set_next_number(1)

        yield from self.run_puzzle_solver()
        if self.stopped_for_a_shiny():
            return
        self.assertRegex(context.message, f"The glassblower made 1 {item.name}!")
        self.assertEqual(owned + 1, item.count_owned())
        self.assertLess(get_ashes(), item.price)
        self.assertEqual(2, get_event_var("GLASS_WORKSHOP_STATE"))

    @with_master_test_states(GLASS_WORKSHOP)
    @with_frame_timeout(25000)
    def test_it_makes_a_decoration_in_all_languages(self):
        from modules.memory import set_event_var
        from modules.modes.util.glass_workshop import GLASS_ITEMS

        # Pretty Chair and Pretty Desk go to the PC: this checks where the save game keeps them. Some saves already
        # have 10 chairs, the most the PC holds.
        item = next((item for item in GLASS_ITEMS if item.is_decoration and item.room_for_more() > 0), None)
        if item is None:
            self.fail("No room for a Pretty Chair nor a Pretty Desk in the PC's decorations.")
        set_event_var("ASH_GATHER_COUNT", item.price - 50)
        owned = item.count_owned()
        choose_option(item.name)
        set_next_number(1)

        yield from self.run_puzzle_solver()
        if self.stopped_for_a_shiny():
            return
        self.assertEqual(owned + 1, item.count_owned())

    @with_master_test_states(GLASS_WORKSHOP)
    @with_frame_timeout(25000)
    def test_it_collects_ashes_only_in_all_languages(self):
        from modules.context import context
        from modules.modes.util.glass_workshop import get_ashes

        target = get_ashes() + 50
        choose_option("Ashes only")
        set_next_number(target)

        yield from self.run_puzzle_solver()
        if self.stopped_for_a_shiny():
            return
        self.assertRegex(context.message, "Collected [0-9]+ ashes!")
        self.assertGreaterEqual(get_ashes(), target)

    @with_english_states("Emerald", "Ruby")
    @with_frame_timeout(10000)
    def test_it_first_picks_up_an_item_left_with_the_glassblower(self):
        from modules.context import context
        from modules.memory import get_event_var, set_event_var
        from modules.modes.util.glass_workshop import GLASS_ITEMS, get_ashes

        white_flute = next(item for item in GLASS_ITEMS if item.name == "White Flute")
        blue_flute = next(item for item in GLASS_ITEMS if item.name == "Blue Flute")
        # A White Flute he made while the bag was full (VAR_GLASS_WORKSHOP_STATE is 10 + its row in the menu)
        set_event_var("GLASS_WORKSHOP_STATE", 10 + white_flute.menu_index)
        set_event_var("ASH_GATHER_COUNT", blue_flute.price)
        white_flutes = white_flute.count_owned()
        blue_flutes = blue_flute.count_owned()
        choose_option(blue_flute.name)

        # He gives it before the windows open, so that the room they offer is what is left after it
        asked = {}

        def answer(message, minimum, maximum, *args, **kwargs):
            asked["white flutes"] = white_flute.count_owned()
            asked["maximum"] = maximum
            asked["room"] = blue_flute.room_for_more()
            return 1

        mocked_ask_for_number.side_effect = answer

        yield from self.run_puzzle_solver()
        self.assertRegex(context.message, "The glassblower made 1 Blue Flute!")
        self.assertEqual(white_flutes + 1, asked["white flutes"])
        self.assertEqual(min(99, asked["room"]), asked["maximum"])
        self.assertEqual(white_flutes + 1, white_flute.count_owned())
        self.assertEqual(blue_flutes + 1, blue_flute.count_owned())
        self.assertEqual(0, get_ashes())
        self.assertEqual(2, get_event_var("GLASS_WORKSHOP_STATE"))

    @with_master_test_states(GLASS_WORKSHOP)
    @with_frame_timeout(100)
    def test_it_makes_nothing_while_an_item_left_with_the_glassblower_has_no_room_in_all_languages(self):
        from modules.context import context
        from modules.memory import get_event_var, set_event_var, write_to_save_block
        from modules.modes.util.glass_workshop import (
            ASHES_ONLY_LABEL,
            GLASS_ITEMS,
            MAX_ASHES,
            ask_for_glass_workshop_goal,
            get_ashes,
            pick_up_waiting_glass_item,
        )

        # A Pretty Desk he made while the PC's desks were full, and they still are (10 Small Desks)
        pretty_desk = next(item for item in GLASS_ITEMS if item.name == "Pretty Desk")
        offset = pretty_desk.decoration_offsets[0] if context.rom.is_rs else pretty_desk.decoration_offsets[1]
        write_to_save_block(bytes([DESKS[0]] * 10), 1, offset)
        set_event_var("GLASS_WORKSHOP_STATE", 10 + pretty_desk.menu_index)
        self.assertEqual(0, pretty_desk.room_for_more())

        # It stays with him: the bot doesn't talk to him
        yield from pick_up_waiting_glass_item()
        self.assertEqual(10 + pretty_desk.menu_index, get_event_var("GLASS_WORKSHOP_STATE"))

        # He gives it before making anything else, so only ashes can be chosen
        mocked_ask_for_choice_scroll.side_effect = None
        mocked_ask_for_choice_scroll.return_value = None
        self.assertIsNone(ask_for_glass_workshop_goal())
        choices = mocked_ask_for_choice_scroll.call_args.args[0]
        for item, choice in zip(GLASS_ITEMS, choices):
            self.assertFalse(choice.button_enable, choice.button_label)
            # The console (headless mode) lists them too: picking one chooses nothing
            mocked_ask_for_choice_scroll.return_value = choice.button_label
            self.assertIsNone(ask_for_glass_workshop_goal(), choice.button_label)
            if item.room_for_more() > 0:
                self.assertEqual(f"{item.name}\nPretty Desk waiting", choice.button_label)
            else:
                self.assertEqual(f"{item.name}\n{'PC' if item.is_decoration else 'Bag'} full", choice.button_label)
        self.assertEqual(ASHES_ONLY_LABEL, choices[-1].button_label)
        self.assertEqual(get_ashes() < MAX_ASHES, choices[-1].button_enable)
        yield

    @with_english_states("Emerald", "Ruby")
    @with_frame_timeout(60000)
    def test_it_makes_more_items_than_the_soot_sack_holds_ashes_for(self):
        from modules.context import context
        from modules.memory import set_event_var
        from modules.modes.util.glass_workshop import GLASS_ITEMS, MAX_ASHES, get_ashes

        # 40 Blue Flutes cost 10000 ashes, but the Soot Sack holds 9999: it makes 39, collects again, makes the last one
        blue_flute = next(item for item in GLASS_ITEMS if item.name == "Blue Flute")
        set_event_var("ASH_GATHER_COUNT", MAX_ASHES)
        owned = blue_flute.count_owned()
        choose_option(blue_flute.name)
        set_next_number(40)

        yield from self.run_puzzle_solver()
        if self.stopped_for_a_shiny():
            return
        self.assertRegex(context.message, "The glassblower made 40 Blue Flutes!")
        self.assertEqual(owned + 40, blue_flute.count_owned())
        self.assertLess(get_ashes(), blue_flute.price)
