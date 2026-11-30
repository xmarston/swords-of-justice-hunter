"""Brain vs. a simulated game (menus, camp, battle), with faults injected."""

from dataclasses import FrozenInstanceError, dataclass, field
from typing import NamedTuple

import pytest

from sojhunter import i18n
from sojhunter.hunt import brain as b
from sojhunter.vision.detectors import XMENU_SLOT_COUNT, State

CAMP_ITEMS = ("toys", "cooking", "leave")
CAMP, OPTIONS = 9, 8  # the game's default X menu layout
BATTLE_ITEMS = ("fight", "pokemon", "bag", "run")
FPS = 60

i18n.set_language("es")  # the tests read reasons in Spanish


@dataclass
class FakeResult:
    flee: bool = True
    reasons: list = field(default_factory=list)
    max_sparkle: float = 0.0
    pa_shiny: bool = False
    recalibrate: bool = False

    @property
    def verdict(self):
        class V:
            shiny = self.pa_shiny

        return V()


class Hit(NamedTuple):
    """One button press as seen by the screen it lands on."""

    t: float
    key: str
    det: str


class FakeGame:
    def __init__(self, screen="overworld", xcursor=CAMP, camp=CAMP, options=OPTIONS):
        self.screen = screen
        self.xcursor = xcursor
        self.camp, self.options = camp, options
        self.script = []  # [(until_t, screen)], then self.after
        self.after = screen
        self.ignore = 0  # presses to ignore
        self.dead = False
        self.no_encounter = 0
        self.flee_fail = 0
        self.presses = []
        self.verdicts = []

    def at(self, t):
        while self.script and t >= self.script[0][0]:
            self.script.pop(0)
            if not self.script:
                self.screen = self.after
        if self.script:
            return self.script[0][1]
        return self.screen

    def play(self, t, seq, final):
        self.script, now = [], t
        for dur, s in seq:
            now += dur
            self.script.append((now, s))
        self.after = final
        self.screen = final

    def press(self, t, key):
        self.presses.append((t, key, self.at(t)))
        if self.dead or self.script:
            return
        if self.ignore:
            self.ignore -= 1
            return
        name, _, det = self.screen.partition(":")
        handler = {
            "overworld": self._press_overworld,
            "xmenu": self._press_xmenu,
            "options": self._press_options,
            "camp": self._press_camp,
            "camp_menu": self._press_camp_menu,
            "battle_menu": self._press_battle_menu,
        }.get(name)
        if handler:
            handler(Hit(t, key, det))

    def _press_overworld(self, hit):
        if hit.key == "X":
            self.screen = f"xmenu:{self.xcursor}"

    def _press_xmenu(self, hit):
        r, c = divmod(int(hit.det), 5)
        if hit.key in ("UP", "DOWN", "LEFT", "RIGHT"):
            r = max(0, min(1, r + {"UP": -1, "DOWN": 1}.get(hit.key, 0)))
            c = max(0, min(4, c + {"LEFT": -1, "RIGHT": 1}.get(hit.key, 0)))
            self.xcursor = r * 5 + c
            self.screen = f"xmenu:{self.xcursor}"
        elif hit.key == "B":
            self.screen = "overworld"
        elif hit.key == "A" and hit.det == str(self.camp):
            self.play(hit.t, [(3.4, "black"), (1.5, "other")], "camp")
        elif hit.key == "A" and hit.det == str(self.options):
            self.screen = "options"

    def _press_options(self, hit):
        if hit.key == "B":
            self.screen = f"xmenu:{self.options}"

    def _press_camp(self, hit):
        if hit.key == "X":
            self.screen = "camp_menu:toys"

    def _press_camp_menu(self, hit):
        i = CAMP_ITEMS.index(hit.det)
        if hit.key == "RIGHT" and getattr(self, "drop_right_once", False):
            self.drop_right_once = False
        elif hit.key == "RIGHT":
            self.screen = f"camp_menu:{CAMP_ITEMS[min(2, i + 1)]}"
        elif hit.key == "LEFT":
            self.screen = f"camp_menu:{CAMP_ITEMS[(i - 1) % 3]}"
        elif hit.key == "B":
            self.screen = "camp"
        elif hit.key == "A" and hit.det == "leave":
            if self.no_encounter:
                self.no_encounter -= 1
                self.play(hit.t, [(2.7, "black"), (1.0, "other")], "overworld")
            else:
                self.play(
                    hit.t,
                    [
                        (2.7, "black"),
                        (0.3, "other"),
                        (0.3, "overworld"),
                        (0.8, "other"),
                        (0.1, "white"),
                        (1.5, "other"),
                        (2.2, "battle_dialog"),
                        (0.4, "other"),
                        (2.5, "battle_dialog"),
                        (1.2, "other"),
                    ],
                    "battle_menu:fight",
                )

    def _press_battle_menu(self, hit):
        i = BATTLE_ITEMS.index(hit.det)
        if hit.key == "UP":
            self.screen = f"battle_menu:{BATTLE_ITEMS[(i - 1) % 4]}"
        elif hit.key == "DOWN":
            self.screen = f"battle_menu:{BATTLE_ITEMS[(i + 1) % 4]}"
        elif hit.key == "A" and hit.det == "run":
            if self.flee_fail:
                self.flee_fail -= 1
                self.play(
                    hit.t, [(0.7, "battle_dialog"), (1.0, "other")], "battle_menu:fight"
                )
            else:
                self.play(
                    hit.t,
                    [
                        (0.7, "battle_dialog"),
                        (1.5, "other"),
                        (1.0, "black"),
                        (0.3, "other"),
                    ],
                    "overworld",
                )


def simulate(game, results=None, max_counted=3, limit=600.0):
    """Returns (counted, stops, brain, game)."""
    brain = b.Brain(camp_slot=game.camp)
    results = list(results or [])
    counted, stops = 0, []
    t = 0.0
    in_battle_since = None
    battle_presses = 0
    while t < limit and counted < max_counted and not stops:
        name, _, det = game.at(t).partition(":")
        acts = brain.observe(t, State(name, det or None))
        for a in acts:
            if isinstance(a, b.Press):
                if in_battle_since is not None:
                    battle_presses += 1
                game.press(t, a.key)
                t += 0.2
                brain.after_press(t)
            elif isinstance(a, b.StartEncounter):
                in_battle_since = t
                # The judge watches until the battle menu is up.
                while not game.at(t).startswith("battle_menu"):
                    t += 1 / FPS
                    assert t < limit
                t += 0.15 + getattr(
                    game, "judge_delay", 0.0
                )  # sparkle analysis can lag
                res = results.pop(0) if results else FakeResult()
                in_battle_since = None
                game.verdicts.append(t)
                name2, _, det2 = game.at(t).partition(":")
                for a2 in brain.encounter_result(res, t, State(name2, det2 or None)):
                    if isinstance(a2, b.Stop):
                        stops.append(a2)
                    elif isinstance(a2, b.Press):
                        game.press(t, a2.key)
                        t += 0.2
                        brain.after_press(t)
            elif isinstance(a, b.Counted):
                counted += 1
            elif isinstance(a, b.Stop):
                stops.append(a)
        t += 1 / FPS
    return counted, stops, brain, game


def test_normal_cycles():
    counted, stops, _brain, _game = simulate(FakeGame())
    assert counted == 3
    assert not stops


def test_start_in_options_menu():
    counted, stops, *_ = simulate(FakeGame("options", xcursor=OPTIONS))
    assert counted == 3
    assert not stops


def test_cursor_left_on_trainer_card():
    counted, stops, *_ = simulate(FakeGame(xcursor=7))
    assert counted == 3
    assert not stops


def test_start_in_camp_and_in_camp_menu():
    for screen in ("camp", "camp_menu:cooking", "xmenu:0"):
        counted, stops, *_ = simulate(FakeGame(screen))
        assert counted == 3, screen
        assert not stops, screen


def test_ignored_press_is_retried():
    g = FakeGame()
    g.ignore = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3
    assert not stops


def test_dead_controller_stops_with_help():
    g = FakeGame()
    g.dead = True
    counted, stops, *_ = simulate(g)
    assert counted == 0
    assert stops
    assert stops[0].kind == "error"
    assert "ESP32" in stops[0].reason


def test_shiny_stops_and_never_presses_again():
    g = FakeGame()
    counted, stops, brain, game = simulate(
        g, results=[FakeResult(), FakeResult(False, ["sparkles alpha 2.4"], 2.4)]
    )
    assert counted == 1
    assert stops
    assert stops[0].kind == "shiny"
    last_salir = max(t for t, k, s in game.presses if s == "camp_menu:leave")
    assert not [p for p in game.presses if p[0] > last_salir + 0.5], (
        "pressed something after the shiny battle began"
    )
    assert brain.observe(9999, State("battle_menu", "fight")) == []


def test_odd_encounter_is_check_not_flee():
    counted, stops, *_ = simulate(
        FakeGame(), results=[FakeResult(False, ["gap 1.30s (normal 0.42s)"])]
    )
    assert counted == 0
    assert stops
    assert stops[0].kind == "check"


def test_recalibrate_hint_reaches_the_stop():
    # Dialog lengths off, nothing shiny-like: the stop offers to recalibrate. Never for a shiny.
    odd = FakeResult(False, ["dialog2 3.10s (normal 2.48s)"], recalibrate=True)
    _, stops, *_ = simulate(FakeGame(), results=[odd])
    assert stops
    assert stops[0].kind == "check"
    assert stops[0].recalibrate
    shiny = FakeResult(False, ["sparkles alpha 2.4"], 2.4, recalibrate=True)
    _counted, stops, *_ = simulate(FakeGame(), results=[shiny])
    assert stops
    assert stops[0].kind == "shiny"
    assert not stops[0].recalibrate


def test_no_encounter_retries():
    g = FakeGame()
    g.no_encounter = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3
    assert not stops


def test_battle_already_on_screen_is_left_alone():
    g = FakeGame("battle_menu:fight")
    _counted, stops, _brain, game = simulate(g)
    assert stops
    assert stops[0].kind == "check"
    assert not game.presses


def test_flee_failure_retried():
    g = FakeGame()
    g.flee_fail = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3
    assert not stops


def test_flee_is_quick_after_verdict():
    # From the verdict to the A on HUIR: one UP, then the cursor checked on HUIR, then A.
    g = FakeGame()
    counted, stops, _brain, game = simulate(g)
    assert counted == 3
    assert not stops
    a_huir = [t for t, k, s in game.presses if k == "A" and s == "battle_menu:run"]
    gaps = [min(a - v for a in a_huir if a >= v) for v in game.verdicts]
    assert max(gaps) <= 0.6, gaps


def test_camp_menu_double_right_with_one_dropped():
    # If one of the two RIGHTs is lost, the cursor stops on Cocinar and one more RIGHT fixes it.
    g = FakeGame()
    g.drop_right_once = True
    counted, stops, _brain, game = simulate(g)
    assert counted == 3
    assert not stops
    assert not [
        p
        for p in game.presses
        if p[1] == "A" and p[2] != "camp_menu:leave" and p[2].startswith("camp_menu")
    ]


def test_slow_verdict_still_flees():
    # Live 2026-11-29: the verdict came ~8 s after the battle started and the flee timer counted
    # from the battle start, so it stopped with "Esperaba el menú de combate" on a normal menu.
    g = FakeGame()
    g.judge_delay = 9.9
    counted, stops, *_ = simulate(g)
    assert counted == 3
    assert not stops, stops


def test_camp_in_another_slot():
    # Players can rearrange the X menu: Camp in the top row, cursor starting far from it.
    for camp, start in ((2, 9), (0, 5), (5, 4)):
        counted, stops, _brain, _game = simulate(
            FakeGame(xcursor=start, camp=camp, options=8 if camp != 8 else 7)
        )
        assert counted == 3, (camp, start, stops)
        assert not stops, (camp, start, stops)


# ----------------------------------------------------------------------------- direct drives
def drive(brain, screen, start, seconds):
    """Show `screen` to the brain for `seconds` at 60 fps; returns every action it gave."""
    name, _, det = screen.partition(":")
    state = State(name, det or None)
    acts = []
    t = start
    while t <= start + seconds:
        acts += brain.observe(t, state)
        t += 1 / FPS
    return acts


def brain_in(phase, camp_slot=CAMP, at=0.0):
    brain = b.Brain(camp_slot)
    brain.phase = phase
    brain.phase_t = at
    return brain


def only_stop(acts):
    stops = [a for a in acts if isinstance(a, b.Stop)]
    assert len(stops) == 1, acts
    return stops[0]


@pytest.mark.parametrize("slot", [-1, XMENU_SLOT_COUNT, 99])
def test_camp_slot_out_of_range_is_refused(slot):
    with pytest.raises(ValueError, match="camp_slot"):
        b.Brain(slot)


@pytest.mark.parametrize("slot", [0, 5, XMENU_SLOT_COUNT - 1])
def test_camp_slot_in_range_is_accepted(slot):
    assert b.Brain(slot).camp_state == f"xmenu:{slot}"


def test_phase_values_are_part_of_the_ui_contract():
    assert [p.value for p in b.Phase] == [
        "start",
        "open_menu",
        "xmenu",
        "entering",
        "camp",
        "camp_menu_open",
        "camp_menu",
        "leaving",
        "encounter",
        "flee",
        "fleeing",
        "stopped",
    ]
    for p in b.Phase:
        assert i18n.t(f"phase.{p}") != f"phase.{p}", "locale key missing"
    assert b.Brain().phase == "start"  # a StrEnum is still the plain string


def test_every_phase_has_a_handler():
    brain = b.Brain()
    assert set(brain._handlers) == set(b.Phase)


def test_actions_are_immutable():
    stop = b.Stop("check", "why")
    with pytest.raises(FrozenInstanceError):
        stop.kind = "shiny"
    with pytest.raises(FrozenInstanceError):
        b.Press("A").key = "B"


def test_screens_must_hold_before_the_brain_acts():
    assert drive(b.Brain(), "overworld", 1.0, 0.2) == []
    assert drive(b.Brain(), "overworld", 1.0, 0.3) == [b.Press("X")]


def test_nothing_happens_after_a_stop_or_during_an_encounter():
    for phase in (b.Phase.STOPPED, b.Phase.ENCOUNTER):
        brain = brain_in(phase)
        assert drive(brain, "overworld", 1.0, 1.0) == []
        assert brain.phase == phase


def test_recoveries_are_limited():
    acts = drive(b.Brain(), "options", 1.0, 1.0)
    assert [a for a in acts if isinstance(a, b.Press)] == [
        b.Press("B")
    ] * b.MAX_RECOVERIES
    stop = only_stop(acts)
    assert stop.kind == "error"
    assert stop.key == "stop.cannot_return_map"
    assert stop.reason == i18n.t(
        "stop.cannot_return_map", why=i18n.t("stop.why_options")
    )


def test_the_recovery_budget_is_refilled_by_a_counted_encounter():
    brain = b.Brain()
    brain.recoveries = b.MAX_RECOVERIES
    brain.phase = b.Phase.FLEEING
    brain.phase_t = 0.0
    acts = drive(brain, "overworld", 1.0, 0.5)
    assert b.Counted() in acts
    assert brain.recoveries == 0


def test_unknown_screen_at_start_gives_up_after_20_s():
    brain = b.Brain()
    assert drive(brain, "other", 0.0, b.START_UNKNOWN_TIMEOUT_S - 1) == []
    stop = only_stop(drive(brain, "other", b.START_UNKNOWN_TIMEOUT_S - 1, 3))
    assert stop.key == "stop.screen_unknown"
    assert stop.kind == "error"


def test_leaving_without_any_event_times_out():
    brain = brain_in(b.Phase.LEAVING)
    assert drive(brain, "other", 0.0, b.LEAVING_TIMEOUT_S - 1) == []
    stop = only_stop(drive(brain, "other", b.LEAVING_TIMEOUT_S - 1, 3))
    assert (stop.kind, stop.key) == ("error", "stop.nothing_after_leave")


def test_leaving_into_a_battle_without_the_flash_is_left_alone():
    brain = brain_in(b.Phase.LEAVING)
    stop = only_stop(drive(brain, "battle_menu:fight", 1.0, 0.5))
    assert (stop.kind, stop.key) == ("check", "stop.battle_no_flash")


def test_no_pokemon_after_leaving_retries_then_gives_up():
    t = 0.0
    for _ in range(b.MAX_NO_ENCOUNTER):
        brain_phase = brain_in(b.Phase.LEAVING, at=t)
        assert drive(brain_phase, "overworld", t, b.NO_ENCOUNTER_WAIT_S + 0.5) == [
            b.Press("X")
        ]
    brain = brain_in(b.Phase.LEAVING)
    brain.no_encounter = b.MAX_NO_ENCOUNTER
    stop = only_stop(drive(brain, "overworld", 0.0, b.NO_ENCOUNTER_WAIT_S + 0.5))
    assert (stop.kind, stop.key) == ("error", "stop.no_pokemon")


def test_leave_pressed_but_ignored_is_retried_twice_then_the_controller_is_blamed():
    brain = brain_in(b.Phase.LEAVING)
    acts = drive(brain, "camp_menu:leave", 0.0, b.LEAVING_RETRY_S + 0.3)
    assert acts[:2] == [b.Press("A")] * 2
    stop = only_stop(acts)
    assert stop.key == b.CONTROLLER_HELP
    assert stop.kind == "error"


def test_flee_gives_up_after_three_attempts():
    game = FakeGame()
    game.flee_fail = 10
    _, stops, *_ = simulate(game)
    assert len(stops) == 1
    assert (stops[0].kind, stops[0].key) == ("check", "stop.cannot_flee")


def test_xmenu_cursor_that_never_moves_is_given_up_on():
    game = FakeGame("xmenu:0", xcursor=0)
    game.ignore = 1000
    _, stops, _, game = simulate(game)
    assert (stops[0].kind, stops[0].key) == ("error", "stop.camp_cursor")
    assert len(game.presses) == b.MAX_XMENU_MOVES


def test_camp_menu_cursor_that_never_moves_is_given_up_on():
    game = FakeGame("camp_menu:toys")
    game.ignore = 1000
    _, stops, _, game = simulate(game)
    assert (stops[0].kind, stops[0].key) == ("error", "stop.leave_cursor")
    # The first move is two RIGHTs at once, then one per check.
    assert len(game.presses) == b.MAX_CAMP_MENU_MOVES + 1


def next_actions(brain, screen, t, limit=30.0):
    """Show `screen` frame by frame until the brain acts; returns (actions, time)."""
    name, _, det = screen.partition(":")
    state = State(name, det or None)
    end = t + limit
    while t < end:
        acts = brain.observe(t, state)
        if acts:
            return acts, t
        t += 1 / FPS
    raise AssertionError("the brain never acted")


def test_battle_menu_cursor_that_never_moves_is_given_up_on():
    brain = brain_in(b.Phase.ENCOUNTER)
    first = brain.encounter_result(FakeResult(), 1.0, State("battle_menu", "fight"))
    assert first == [b.Press("UP")]
    t, downs = 1.0, 0
    while True:
        brain.after_press(t)
        acts, t = next_actions(brain, "battle_menu:fight", t)
        if isinstance(acts[0], b.Stop):
            break
        assert acts == [b.Press("DOWN")]
        downs += 1
    assert downs == b.MAX_FLEE_CURSOR_MOVES - 1  # the UP above was the first move
    assert (acts[0].kind, acts[0].key) == ("error", "stop.run_cursor")


def test_an_unexpected_screen_instead_of_the_battle_menu_asks_for_a_check():
    brain = brain_in(b.Phase.ENCOUNTER)
    assert brain.encounter_result(FakeResult(), 1.0, State("other")) == []
    stop = only_stop(drive(brain, "other", 1.0, b.FLEE_MENU_TIMEOUT_S + 1))
    assert (stop.kind, stop.key) == ("check", "stop.menu_other")


def test_a_flickering_screen_instead_of_the_battle_menu_asks_for_a_check():
    brain = brain_in(b.Phase.ENCOUNTER)
    assert brain.encounter_result(FakeResult(), 1.0, State("other")) == []
    acts, t = [], 1.0
    while not acts and t < 20:  # never stable for the debounce time
        t += 1 / FPS
        acts = brain.observe(t, State("black" if round(t * FPS) % 2 else "other"))
    stop = only_stop(acts)
    assert (stop.kind, stop.key) == ("check", "stop.menu_missing")
    assert t > 1.0 + b.FLEE_MENU_TIMEOUT_S


def test_encounter_result_outside_an_encounter_does_nothing():
    for phase in b.Phase:
        if phase == b.Phase.ENCOUNTER:
            continue
        brain = brain_in(phase)
        assert brain.encounter_result(FakeResult(False, ["odd"]), 5.0) == []
        assert brain.phase == phase


def test_sparkles_at_the_stop_threshold_are_a_shiny_even_if_the_judge_said_flee():
    brain = brain_in(b.Phase.ENCOUNTER)
    odd = FakeResult(False, ["sparkles alpha 1.00"], max_sparkle=1.0, recalibrate=True)
    stop = only_stop(brain.encounter_result(odd, 2.0))
    assert stop.kind == "shiny"
    assert not stop.recalibrate
    assert brain.phase == b.Phase.STOPPED


def test_sparkles_just_below_the_threshold_only_ask_for_a_check():
    brain = brain_in(b.Phase.ENCOUNTER)
    stop = only_stop(brain.encounter_result(FakeResult(False, ["x"], 0.99), 2.0))
    assert stop.kind == "check"


def test_pa_shiny_verdict_is_a_shiny_without_sparkles():
    brain = brain_in(b.Phase.ENCOUNTER)
    stop = only_stop(brain.encounter_result(FakeResult(False, ["x"], 0.0, True), 2.0))
    assert stop.kind == "shiny"


def test_stop_reason_lists_the_judges_reasons():
    brain = brain_in(b.Phase.ENCOUNTER)
    stop = only_stop(brain.encounter_result(FakeResult(False, ["a", "b"]), 2.0))
    assert stop.key == "stop.encounter"
    assert "a; b" in stop.reason
