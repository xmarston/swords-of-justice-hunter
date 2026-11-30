"""Decision logic of the camp-reset hunt.

Kept free of any I/O so it can be tested with a simulated game (tests/test_brain.py).

The runner feeds it (time, screen state) and executes what it returns:
    Press(key)            press a button / d-pad direction, then call after_press()
    StartEncounter(t0)    battle started: judge every frame from t0 with Encounter
    Counted()             one more encounter seen and fled from
    Stop(kind, reason)    stop and send no more input ("shiny", "check" or "error")

Cycle:
    overworld --X--> X menu --(cursor to Campamento)--A--> camp --X--> camp menu
    --(cursor to Salir)--A--> [no input] --> white flash = battle --> judge
    --> normal: cursor to HUIR, A --> overworld --> again
        anything else: Stop, untouched.

Rules:
  * Only stable states count (seen continuously for a short time), and only
    frames that arrived after the last press finished (+ a short settle).
  * Every A is pressed only after the cursor is confirmed on the right entry.
  * Between "A on Salir" and the end of the battle analysis nothing is pressed.
  * A press that doesn't change the screen is retried twice; then we assume the
    controller is being ignored (seen when the ESP32 needs replugging) and stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from sojhunter import i18n
from sojhunter.hunt.encounter import SPARKLE_STOP
from sojhunter.vision.detectors import XMENU_COLS, XMENU_SLOT_COUNT, State

if TYPE_CHECKING:
    from collections.abc import Callable

    from sojhunter.hunt.encounter import Result

__all__ = [
    "CONTROLLER_HELP",
    "DEFAULT_CAMP_SLOT",
    "Action",
    "Brain",
    "Counted",
    "Phase",
    "Press",
    "StartEncounter",
    "Stop",
    "StopKind",
]

StopKind = Literal["user", "shiny", "check", "error"]


class Phase(StrEnum):
    """Where the brain is in the cycle.

    The values are shown to the user (locale keys ``phase.<value>``) and sent in
    /api/state, so they must not change.
    """

    START = "start"
    OPEN_MENU = "open_menu"
    XMENU = "xmenu"
    ENTERING = "entering"
    CAMP = "camp"
    CAMP_MENU_OPEN = "camp_menu_open"
    CAMP_MENU = "camp_menu"
    LEAVING = "leaving"
    ENCOUNTER = "encounter"
    FLEE = "flee"
    FLEEING = "fleeing"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Press:
    """Press a button (``"A"``) or a d-pad direction (``"UP"``)."""

    key: str


@dataclass(frozen=True, slots=True)
class StartEncounter:
    """A battle started at monotonic time `t0` (the white flash)."""

    t0: float


@dataclass(frozen=True, slots=True)
class Counted:
    """One more encounter was seen and fled from."""


@dataclass(frozen=True, slots=True)
class Stop:
    """Stop the hunt and send no more input."""

    kind: StopKind
    reason: str  # shown to the user, in the active language
    key: str = ""  # i18n key of the reason: compare this, never the translated text
    # Only the dialog lengths were off and nothing pointed at a shiny: offer to recalibrate.
    recalibrate: bool = False


Action = Press | StartEncounter | Counted | Stop
type _Handler = Callable[[str | None, float], list[Action] | None]

# How long a screen must hold before we act on it. Measured on the 2026-11-29 21:42 recording (60 fps):
# false "camp" readings in fades last at most 0.13 s, false "overworld" readings never happened.
DEBOUNCE = {
    "camp": 0.3,
    "overworld": 0.25,
    "battle_menu": 0.1,
}  # huge margins (cursor 0-1 vs pills 253); the cursor is still checked before A
DEBOUNCE_DEFAULT = 0.2
SETTLE = 0.15  # ignore frames right after a press (capture latency)
CONTROLLER_HELP = (
    "stop.controller_help"  # key of the "console ignores the controller" stop
)
DEFAULT_CAMP_SLOT = 9  # where the game puts Camp in the X menu

# Limits, in seconds on screen in one phase / counts of attempts. Everything here is generous
# compared with how long the game really takes; they only exist so a stuck hunt ends.
MAX_PRESS_RETRIES = 2  # an ignored press is repeated this many times, then we give up
MAX_RECOVERIES = 6  # presses of B to get back to the map before giving up
START_UNKNOWN_TIMEOUT_S = 20.0  # screen not recognised at the start
OPEN_MENU_RETRY_S = 2.0  # X pressed, still on the overworld
OPEN_MENU_TIMEOUT_S = 6.0
XMENU_BLANK_TIMEOUT_S = 4.0  # no stable screen in the X menu
XMENU_CURSOR_UNKNOWN_S = 3.0  # cursor not found in the X menu
MAX_XMENU_MOVES = 12  # cursor moves to reach Camp
ENTERING_RETRY_S = 2.5  # A pressed on Camp, still on the X menu
ENTERING_TIMEOUT_S = 20.0  # includes the loading screen
CAMP_TIMEOUT_S = 10.0
CAMP_MENU_OPEN_RETRY_S = 2.0
CAMP_MENU_OPEN_TIMEOUT_S = 6.0
CAMP_MENU_BLANK_TIMEOUT_S = 4.0
MAX_CAMP_MENU_MOVES = 6  # cursor moves to reach Leave
LEAVING_RETRY_S = 2.5  # A pressed on Leave, still on the camp menu
NO_ENCOUNTER_WAIT_S = 8.0  # back on the overworld after leaving: no Pokémon appeared
MAX_NO_ENCOUNTER = 3  # such misses in a row before giving up
LEAVING_TIMEOUT_S = 25.0
FLEE_MENU_TIMEOUT_S = 10.0  # battle menu expected but not stable
MAX_FLEE_CURSOR_MOVES = 6  # cursor moves to reach Run
FLEE_RETRY_S = 1.5  # A pressed on Run, menu still showing
MAX_FLEE_ATTEMPTS = 3
FLEEING_TIMEOUT_S = 20.0

_XMENU_COLUMNS = len(XMENU_COLS)
_NEUTRAL_SCREENS = (
    "black",
    "white",
    "other",
)  # fades and transitions: nothing to act on


class Brain:
    """The state machine of the hunt. Feed it screens with `observe()`; it returns actions."""

    def __init__(self, camp_slot: int = DEFAULT_CAMP_SLOT) -> None:
        if not 0 <= camp_slot < XMENU_SLOT_COUNT:
            raise ValueError(f"camp_slot must be 0-{XMENU_SLOT_COUNT - 1}")
        self.camp_slot = camp_slot
        self.camp_state = f"xmenu:{camp_slot}"
        self.phase = Phase.START
        self.t = 0.0
        self.phase_t: float | None = None
        self.raw: str | None = None
        self.raw_since = 0.0
        self.ignore_until = 0.0
        self.tries = 0
        self.moves = 0
        self.recoveries = 0
        self.no_encounter = 0
        self.flee_attempts = 0
        self._handlers: dict[Phase, _Handler] = {
            Phase.START: self._start,
            Phase.OPEN_MENU: self._open_menu,
            Phase.XMENU: self._xmenu,
            Phase.ENTERING: self._entering,
            Phase.CAMP: self._camp,
            Phase.CAMP_MENU_OPEN: self._camp_menu_open,
            Phase.CAMP_MENU: self._camp_menu,
            Phase.LEAVING: self._leaving,
            Phase.ENCOUNTER: self._idle,
            Phase.FLEE: self._flee,
            Phase.FLEEING: self._fleeing,
            Phase.STOPPED: self._idle,
        }
        missing = set(Phase) - set(self._handlers)
        if missing:
            raise RuntimeError(f"phases without a handler: {sorted(missing)}")

    # ------------------------------------------------------------------ plumbing
    def observe(self, t: float, state: State) -> list[Action]:
        """Feed the screen seen at monotonic time `t`; returns what to do about it."""
        self.t = t
        if self.phase_t is None:
            self.phase_t = t
        if self.phase in (Phase.ENCOUNTER, Phase.STOPPED) or t < self.ignore_until:
            return []
        s = str(state)
        if s != self.raw:
            self.raw, self.raw_since = s, t
        need = DEBOUNCE.get(state.name, DEBOUNCE_DEFAULT)
        stable = self.raw if t - self.raw_since >= need else None
        return self._handlers[self.phase](stable, t - self.phase_t) or []

    def after_press(self, t_done: float) -> None:
        """Call once the press has physically finished."""
        self.raw = None
        self.phase_t = t_done
        self.ignore_until = t_done + SETTLE

    def _goto(self, phase: Phase) -> None:
        self.phase = phase
        self.phase_t = self.t
        self.tries = 0
        self.moves = 0

    def _stop(
        self, kind: StopKind, key: str, *, recalibrate: bool = False, **kw: object
    ) -> list[Action]:
        self.phase = Phase.STOPPED
        return [Stop(kind, i18n.t(key, **kw), key, recalibrate)]

    def _retry_or_stop(self, key: str) -> list[Action]:
        """Press `key` again (an earlier press seems to have been ignored), or give up."""
        if self.tries < MAX_PRESS_RETRIES:
            self.tries += 1
            return [Press(key)]
        return self._stop("error", CONTROLLER_HELP)

    def _recover(self, why: str) -> list[Action]:
        """Press B to get back to the map. `why` is an i18n key."""
        self.recoveries += 1
        if self.recoveries > MAX_RECOVERIES:
            return self._stop("error", "stop.cannot_return_map", why=i18n.t(why))
        self._goto(Phase.START)
        return [Press("B")]

    def _enter(self, phase: Phase, s: str) -> list[Action] | None:
        """Switch to `phase` and let it act on the screen `s` right away."""
        self._goto(phase)
        return self._handlers[phase](s, 0.0)

    def _dispatch(self, s: str) -> list[Action] | None:
        """Re-enter the cycle from whatever stable screen we are on."""
        return self._enter(Phase.START, s)

    # ------------------------------------------------------------------ phases
    def _start(self, s: str | None, e: float) -> list[Action] | None:
        if s is None or s in _NEUTRAL_SCREENS:
            if e > START_UNKNOWN_TIMEOUT_S:
                return self._stop("error", "stop.screen_unknown")
            return None
        if s == "overworld":
            self._goto(Phase.OPEN_MENU)
            return [Press("X")]
        if s.startswith("xmenu:"):
            entry = Phase.XMENU
        elif s == "camp":
            entry = Phase.CAMP
        elif s.startswith("camp_menu:"):
            entry = Phase.CAMP_MENU
        else:
            return self._start_unexpected(s)
        return self._enter(entry, s)

    def _start_unexpected(self, s: str) -> list[Action] | None:
        if s == "options":
            return self._recover("stop.why_options")
        if s.startswith("battle"):
            return self._stop("check", "stop.battle_unseen")
        return None

    def _open_menu(self, s: str | None, e: float) -> list[Action] | None:
        if s and s.startswith("xmenu:"):
            return self._enter(Phase.XMENU, s)
        if s == "overworld" and e > OPEN_MENU_RETRY_S:
            return self._retry_or_stop("X")
        if s and s not in ("overworld", *_NEUTRAL_SCREENS):
            return self._dispatch(s)
        if e > OPEN_MENU_TIMEOUT_S:
            self._goto(Phase.START)
        return None

    def _xmenu(self, s: str | None, e: float) -> list[Action] | None:
        if s is None:
            if e > XMENU_BLANK_TIMEOUT_S:
                self._goto(Phase.START)
            return None
        if not s.startswith("xmenu:"):
            return self._dispatch(s)
        slot = s.split(":", 1)[1]
        if slot == str(self.camp_slot):
            self._goto(Phase.ENTERING)
            return [Press("A")]
        if slot == "unknown":
            if e > XMENU_CURSOR_UNKNOWN_S:
                return self._recover("stop.why_xcursor")
            return None
        return self._move_xmenu_cursor(int(slot))

    def _move_xmenu_cursor(self, slot: int) -> list[Action]:
        self.moves += 1
        if self.moves > MAX_XMENU_MOVES:
            return self._stop("error", "stop.camp_cursor")
        row, col = divmod(slot, _XMENU_COLUMNS)
        target_row, target_col = divmod(self.camp_slot, _XMENU_COLUMNS)
        if row != target_row:
            return [Press("DOWN" if row < target_row else "UP")]
        return [Press("RIGHT" if col < target_col else "LEFT")]

    def _entering(self, s: str | None, e: float) -> list[Action] | None:
        if s == "camp":
            return self._enter(Phase.CAMP, s)
        if s == self.camp_state and e > ENTERING_RETRY_S:
            return self._retry_or_stop("A")
        if s and s not in (*_NEUTRAL_SCREENS, self.camp_state):
            return self._dispatch(s)
        if e > ENTERING_TIMEOUT_S:
            self._goto(Phase.START)
        return None

    def _camp(self, s: str | None, e: float) -> list[Action] | None:
        if s == "camp":
            self._goto(Phase.CAMP_MENU_OPEN)
            return [Press("X")]
        if s and s.startswith("camp_menu:"):
            return self._enter(Phase.CAMP_MENU, s)
        if s and s not in ("black", "other"):
            return self._dispatch(s)
        if e > CAMP_TIMEOUT_S:
            self._goto(Phase.START)
        return None

    def _camp_menu_open(self, s: str | None, e: float) -> list[Action] | None:
        if s and s.startswith("camp_menu:"):
            return self._enter(Phase.CAMP_MENU, s)
        if s == "camp" and e > CAMP_MENU_OPEN_RETRY_S:
            return self._retry_or_stop("X")
        if s and s not in ("camp", "black", "other"):
            return self._dispatch(s)
        if e > CAMP_MENU_OPEN_TIMEOUT_S:
            self._goto(Phase.START)
        return None

    def _camp_menu(self, s: str | None, e: float) -> list[Action] | None:
        if s is None:
            if e > CAMP_MENU_BLANK_TIMEOUT_S:
                self._goto(Phase.START)
            return None
        if s == "camp_menu:leave":
            self._goto(Phase.LEAVING)
            return [Press("A")]
        if s in ("camp_menu:toys", "camp_menu:cooking"):
            self.moves += 1
            if self.moves > MAX_CAMP_MENU_MOVES:
                return self._stop("error", "stop.leave_cursor")
            if s == "camp_menu:toys" and self.moves == 1:
                # The menu always opens on Juguetes and Salir is two to the right: send both at
                # once and check the cursor once (A is still only pressed on a verified Salir).
                return [Press("RIGHT"), Press("RIGHT")]
            return [Press("RIGHT")]
        return self._dispatch(s)

    def _leaving(self, s: str | None, e: float) -> list[Action] | None:
        # From here until the battle has been judged, nothing is pressed
        # (except re-pressing A if the camp menu clearly ignored it).
        if self.raw == "white":
            self._goto(Phase.ENCOUNTER)
            return [StartEncounter(self.raw_since)]
        if s == "camp_menu:leave" and e > LEAVING_RETRY_S:
            return self._retry_or_stop("A")
        if s == "overworld" and e > NO_ENCOUNTER_WAIT_S:
            return self._try_again_without_encounter()
        if s and s.startswith("battle"):
            return self._stop("check", "stop.battle_no_flash")
        if e > LEAVING_TIMEOUT_S:
            return self._stop("error", "stop.nothing_after_leave")
        return None

    def _try_again_without_encounter(self) -> list[Action]:
        """Back on the overworld and no Pokémon appeared: open the menu again, a few times."""
        self.no_encounter += 1
        if self.no_encounter > MAX_NO_ENCOUNTER:
            return self._stop("error", "stop.no_pokemon")
        self._goto(Phase.OPEN_MENU)
        return [Press("X")]

    def _idle(self, s: str | None, e: float) -> list[Action] | None:  # noqa: ARG002 - handler signature
        return None

    def encounter_result(
        self, result: Result, t: float | None = None, state: State | None = None
    ) -> list[Action]:
        """Act on the judge's verdict, once the battle menu is up.

        Args:
            result: The judge's verdict on the battle.
            t: Time of the frame that finished the battle. Timers of the next phase count
                from there, not from the start of the battle (observe() is not called
                during the encounter, so self.t is stale).
            state: The screen on that frame, to act on the battle menu without waiting
                for observe() to debounce it a second time.

        Returns:
            The actions to take; empty when called in the wrong phase.
        """
        if self.phase != Phase.ENCOUNTER:
            return []
        if t is not None:
            self.t = max(self.t, t)
        if result.flee:
            self.flee_attempts = 0
            self._goto(Phase.FLEE)
            self.raw = None
            s = str(state) if state is not None else ""
            if s.startswith("battle_menu:"):
                # The judge has just seen this menu hold steady (MENU_CONFIRM): act on it now
                # instead of waiting for observe() to debounce it a second time.
                self.raw, self.raw_since = s, self.t
                return self._flee(s, 0.0) or []
            return []
        shiny_like = result.verdict.shiny or result.max_sparkle >= SPARKLE_STOP
        head = i18n.t("stop.head_shiny") if shiny_like else i18n.t("stop.head_odd")
        recal = result.recalibrate and not shiny_like
        hint = " " + i18n.t("stop.hint_recalibrate") if recal else ""
        return self._stop(
            "shiny" if shiny_like else "check",
            "stop.encounter",
            recalibrate=recal,
            head=head,
            reasons="; ".join(result.reasons),
            hint=hint,
        )

    def _flee(self, s: str | None, e: float) -> list[Action] | None:
        if s is None:
            if e > FLEE_MENU_TIMEOUT_S:
                return self._stop("check", "stop.menu_missing")
            return None
        if s == "battle_menu:run":
            self._goto(Phase.FLEEING)
            return [Press("A")]
        if s.startswith("battle_menu:"):
            return self._move_flee_cursor(s)
        if e > FLEE_MENU_TIMEOUT_S:
            return self._stop("check", "stop.menu_other", screen=s)
        return None

    def _move_flee_cursor(self, s: str) -> list[Action]:
        self.moves += 1
        if self.moves > MAX_FLEE_CURSOR_MOVES:
            return self._stop("error", "stop.run_cursor")
        # From LUCHAR, UP wraps round to HUIR (what PA does); if it didn't, walk down instead.
        if s == "battle_menu:fight" and self.moves == 1:
            return [Press("UP")]
        return [Press("DOWN")]

    def _fleeing(self, s: str | None, e: float) -> list[Action] | None:
        if s == "overworld":
            self.recoveries = 0
            self.no_encounter = 0
            self._goto(Phase.OPEN_MENU)
            return [Counted(), Press("X")]
        if s and s.startswith("battle_menu:") and e > FLEE_RETRY_S:
            self.flee_attempts += 1
            if self.flee_attempts >= MAX_FLEE_ATTEMPTS:
                return self._stop("check", "stop.cannot_flee")
            self._goto(Phase.FLEE)
            return self._flee(s, 0.0)
        if e > FLEEING_TIMEOUT_S:
            return self._stop("error", "stop.no_map_after_flee")
        return None
