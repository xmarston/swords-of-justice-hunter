"""
Brain vs. a simulated game (menus, camp, battle), with faults injected.

    python -m pytest tests -q        or        python tests/test_brain.py
"""

import pathlib
import sys
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from sojhunter import i18n  # noqa: E402
from sojhunter.hunt import brain as b  # noqa: E402
from sojhunter.vision.detectors import State  # noqa: E402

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
        s = self.screen
        name, _, det = s.partition(":")
        if name == "overworld" and key == "X":
            self.screen = f"xmenu:{self.xcursor}"
        elif name == "xmenu":
            r, c = divmod(int(det), 5)
            if key in ("UP", "DOWN", "LEFT", "RIGHT"):
                r = max(0, min(1, r + {"UP": -1, "DOWN": 1}.get(key, 0)))
                c = max(0, min(4, c + {"LEFT": -1, "RIGHT": 1}.get(key, 0)))
                self.xcursor = r * 5 + c
                self.screen = f"xmenu:{self.xcursor}"
            elif key == "B":
                self.screen = "overworld"
            elif key == "A" and det == str(self.camp):
                self.play(t, [(3.4, "black"), (1.5, "other")], "camp")
            elif key == "A" and det == str(self.options):
                self.screen = "options"
        elif name == "options" and key == "B":
            self.screen = f"xmenu:{self.options}"
        elif name == "camp" and key == "X":
            self.screen = "camp_menu:toys"
        elif name == "camp_menu":
            i = CAMP_ITEMS.index(det)
            if key == "RIGHT" and getattr(self, "drop_right_once", False):
                self.drop_right_once = False
            elif key == "RIGHT":
                self.screen = f"camp_menu:{CAMP_ITEMS[min(2, i + 1)]}"
            elif key == "LEFT":
                self.screen = f"camp_menu:{CAMP_ITEMS[(i - 1) % 3]}"
            elif key == "B":
                self.screen = "camp"
            elif key == "A" and det == "leave":
                if self.no_encounter:
                    self.no_encounter -= 1
                    self.play(t, [(2.7, "black"), (1.0, "other")], "overworld")
                else:
                    self.play(
                        t,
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
        elif name == "battle_menu":
            i = BATTLE_ITEMS.index(det)
            if key == "UP":
                self.screen = f"battle_menu:{BATTLE_ITEMS[(i - 1) % 4]}"
            elif key == "DOWN":
                self.screen = f"battle_menu:{BATTLE_ITEMS[(i + 1) % 4]}"
            elif key == "A" and det == "run":
                if self.flee_fail:
                    self.flee_fail -= 1
                    self.play(
                        t, [(0.7, "battle_dialog"), (1.0, "other")], "battle_menu:fight"
                    )
                else:
                    self.play(
                        t,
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
    counted, stops, brain, game = simulate(FakeGame())
    assert counted == 3 and not stops


def test_start_in_options_menu():
    counted, stops, *_ = simulate(FakeGame("options", xcursor=OPTIONS))
    assert counted == 3 and not stops


def test_cursor_left_on_trainer_card():
    counted, stops, *_ = simulate(FakeGame(xcursor=7))
    assert counted == 3 and not stops


def test_start_in_camp_and_in_camp_menu():
    for screen in ("camp", "camp_menu:cooking", "xmenu:0"):
        counted, stops, *_ = simulate(FakeGame(screen))
        assert counted == 3 and not stops, screen


def test_ignored_press_is_retried():
    g = FakeGame()
    g.ignore = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3 and not stops


def test_dead_controller_stops_with_help():
    g = FakeGame()
    g.dead = True
    counted, stops, *_ = simulate(g)
    assert (
        counted == 0
        and stops
        and stops[0].kind == "error"
        and "ESP32" in stops[0].reason
    )


def test_shiny_stops_and_never_presses_again():
    g = FakeGame()
    counted, stops, brain, game = simulate(
        g, results=[FakeResult(), FakeResult(False, ["sparkles alpha 2.4"], 2.4)]
    )
    assert counted == 1 and stops and stops[0].kind == "shiny"
    last_salir = max(t for t, k, s in game.presses if s == "camp_menu:leave")
    assert not [p for p in game.presses if p[0] > last_salir + 0.5], (
        "pressed something after the shiny battle began"
    )
    assert brain.observe(9999, State("battle_menu", "fight")) == []


def test_odd_encounter_is_check_not_flee():
    counted, stops, *_ = simulate(
        FakeGame(), results=[FakeResult(False, ["gap 1.30s (normal 0.42s)"])]
    )
    assert counted == 0 and stops and stops[0].kind == "check"


def test_recalibrate_hint_reaches_the_stop():
    # Dialog lengths off, nothing shiny-like: the stop offers to recalibrate. Never for a shiny.
    odd = FakeResult(False, ["dialog2 3.10s (normal 2.48s)"], recalibrate=True)
    counted, stops, *_ = simulate(FakeGame(), results=[odd])
    assert stops and stops[0].kind == "check" and stops[0].recalibrate
    shiny = FakeResult(False, ["sparkles alpha 2.4"], 2.4, recalibrate=True)
    counted, stops, *_ = simulate(FakeGame(), results=[shiny])
    assert stops and stops[0].kind == "shiny" and not stops[0].recalibrate


def test_no_encounter_retries():
    g = FakeGame()
    g.no_encounter = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3 and not stops


def test_battle_already_on_screen_is_left_alone():
    g = FakeGame("battle_menu:fight")
    counted, stops, brain, game = simulate(g)
    assert stops and stops[0].kind == "check" and not game.presses


def test_flee_failure_retried():
    g = FakeGame()
    g.flee_fail = 1
    counted, stops, *_ = simulate(g)
    assert counted == 3 and not stops


def test_flee_is_quick_after_verdict():
    # From the verdict to the A on HUIR: one UP, then the cursor checked on HUIR, then A.
    g = FakeGame()
    counted, stops, brain, game = simulate(g)
    assert counted == 3 and not stops
    a_huir = [t for t, k, s in game.presses if k == "A" and s == "battle_menu:run"]
    gaps = [min(a - v for a in a_huir if a >= v) for v in game.verdicts]
    assert max(gaps) <= 0.6, gaps


def test_camp_menu_double_right_with_one_dropped():
    # If one of the two RIGHTs is lost, the cursor stops on Cocinar and one more RIGHT fixes it.
    g = FakeGame()
    g.drop_right_once = True
    counted, stops, brain, game = simulate(g)
    assert counted == 3 and not stops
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
    assert counted == 3 and not stops, stops


def test_camp_in_another_slot():
    # Players can rearrange the X menu: Camp in the top row, cursor starting far from it.
    for camp, start in ((2, 9), (0, 5), (5, 4)):
        counted, stops, brain, game = simulate(
            FakeGame(xcursor=start, camp=camp, options=8 if camp != 8 else 7)
        )
        assert counted == 3 and not stops, (camp, start, stops)


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, e)
    sys.exit(1 if fails else 0)
