"""
Decision logic of the camp-reset hunt, kept free of any I/O so it can be
tested with a simulated game (tests/test_brain.py).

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

from ..vision.detectors import XMENU_SLOT_COUNT, State


@dataclass
class Press:
    key: str


@dataclass
class StartEncounter:
    t0: float


@dataclass
class Counted:
    pass


@dataclass
class Stop:
    kind: str      # "shiny" | "check" | "error"
    reason: str


# How long a screen must hold before we act on it. Measured on the 2026-11-29 21:42 recording (60 fps):
# false "camp" readings in fades last at most 0.13 s, false "overworld" readings never happened.
DEBOUNCE = {"camp": 0.3, "overworld": 0.25,
            "battle_menu": 0.1}   # huge margins (cursor 0-1 vs pills 253); the cursor is still checked before A
DEBOUNCE_DEFAULT = 0.2
SETTLE = 0.15                       # ignore frames right after a press (capture latency)
CONTROLLER_HELP = ("La Switch no reacciona al mando, ni tras reiniciarlo desde el PC. ¿Está encendida? "
                   "Desenchufa el ESP32 del PC, vuelve a enchufarlo y dale a iniciar otra vez.")
DEFAULT_CAMP_SLOT = 9                # where the game puts Camp in the X menu


class Brain:
    def __init__(self, camp_slot: int = DEFAULT_CAMP_SLOT):
        if not 0 <= camp_slot < XMENU_SLOT_COUNT:
            raise ValueError(f"camp_slot must be 0-{XMENU_SLOT_COUNT - 1}")
        self.camp_slot = camp_slot
        self.camp_state = f"xmenu:{camp_slot}"
        self.phase = "start"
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

    # ------------------------------------------------------------------ plumbing
    def observe(self, t: float, state: State) -> list:
        self.t = t
        if self.phase_t is None:
            self.phase_t = t
        if self.phase in ("encounter", "stopped") or t < self.ignore_until:
            return []
        s = str(state)
        if s != self.raw:
            self.raw, self.raw_since = s, t
        need = DEBOUNCE.get(state.name, DEBOUNCE_DEFAULT)
        stable = self.raw if t - self.raw_since >= need else None
        return getattr(self, "_" + self.phase)(stable, t - self.phase_t) or []

    def after_press(self, t_done: float):
        """Call once the press has physically finished."""
        self.raw = None
        self.phase_t = t_done
        self.ignore_until = t_done + SETTLE

    def _goto(self, phase: str):
        self.phase = phase
        self.phase_t = self.t
        self.tries = 0
        self.moves = 0

    def _stop(self, kind: str, reason: str):
        self.phase = "stopped"
        return [Stop(kind, reason)]

    def _recover(self, why: str):
        self.recoveries += 1
        if self.recoveries > 6:
            return self._stop("error", f"No consigo volver al mapa ({why}).")
        self._goto("start")
        return [Press("B")]

    def _dispatch(self, s: str):
        """Re-enter the cycle from whatever stable screen we are on."""
        self._goto("start")
        return self._start(s, 0.0)

    # ------------------------------------------------------------------ phases
    def _start(self, s, e):
        if s is None or s in ("black", "white", "other"):
            if e > 20:
                return self._stop("error", "No reconozco la pantalla desde hace 20 s.")
            return
        if s == "overworld":
            self._goto("open_menu")
            return [Press("X")]
        if s.startswith("xmenu:"):
            self._goto("xmenu")
            return self._xmenu(s, 0.0)
        if s == "camp":
            self._goto("camp")
            return self._camp(s, 0.0)
        if s.startswith("camp_menu:"):
            self._goto("camp_menu")
            return self._camp_menu(s, 0.0)
        if s == "options":
            return self._recover("menu de opciones abierto")
        if s.startswith("battle"):
            return self._stop("check", "Hay un combate en pantalla que no he visto empezar, "
                                       "así que no sé si es shiny. No toco nada: míralo tú.")

    def _open_menu(self, s, e):
        if s and s.startswith("xmenu:"):
            self._goto("xmenu")
            return self._xmenu(s, 0.0)
        if s == "overworld" and e > 2.0:
            if self.tries < 2:
                self.tries += 1
                return [Press("X")]
            return self._stop("error", CONTROLLER_HELP)
        if s and s not in ("overworld", "black", "white", "other"):
            return self._dispatch(s)
        if e > 6:
            self._goto("start")

    def _xmenu(self, s, e):
        if s is None:
            if e > 4:
                self._goto("start")
            return
        if not s.startswith("xmenu:"):
            return self._dispatch(s)
        slot = s.split(":", 1)[1]
        if slot == str(self.camp_slot):
            self._goto("entering")
            return [Press("A")]
        if slot == "unknown":
            if e > 3:
                return self._recover("cursor del menú X no reconocido")
            return
        self.moves += 1
        if self.moves > 12:
            return self._stop("error", "No consigo llevar el cursor a Campamento.")
        r, c = divmod(int(slot), 5)
        tr, tc = divmod(self.camp_slot, 5)
        if r != tr:
            return [Press("DOWN" if r < tr else "UP")]
        return [Press("RIGHT" if c < tc else "LEFT")]

    def _entering(self, s, e):
        if s == "camp":
            self._goto("camp")
            return self._camp(s, 0.0)
        if s == self.camp_state and e > 2.5:
            if self.tries < 2:
                self.tries += 1
                return [Press("A")]
            return self._stop("error", CONTROLLER_HELP)
        if s and s not in ("black", "white", "other", self.camp_state):
            return self._dispatch(s)
        if e > 20:
            self._goto("start")

    def _camp(self, s, e):
        if s == "camp":
            self._goto("camp_menu_open")
            return [Press("X")]
        if s and s.startswith("camp_menu:"):
            self._goto("camp_menu")
            return self._camp_menu(s, 0.0)
        if s and s not in ("black", "other"):
            return self._dispatch(s)
        if e > 10:
            self._goto("start")

    def _camp_menu_open(self, s, e):
        if s and s.startswith("camp_menu:"):
            self._goto("camp_menu")
            return self._camp_menu(s, 0.0)
        if s == "camp" and e > 2.0:
            if self.tries < 2:
                self.tries += 1
                return [Press("X")]
            return self._stop("error", CONTROLLER_HELP)
        if s and s not in ("camp", "black", "other"):
            return self._dispatch(s)
        if e > 6:
            self._goto("start")

    def _camp_menu(self, s, e):
        if s is None:
            if e > 4:
                self._goto("start")
            return
        if s == "camp_menu:leave":
            self._goto("leaving")
            return [Press("A")]
        if s in ("camp_menu:toys", "camp_menu:cooking"):
            self.moves += 1
            if self.moves > 6:
                return self._stop("error", "No consigo llevar el cursor a Salir.")
            if s == "camp_menu:toys" and self.moves == 1:
                # The menu always opens on Juguetes and Salir is two to the right: send both at
                # once and check the cursor once (A is still only pressed on a verified Salir).
                return [Press("RIGHT"), Press("RIGHT")]
            return [Press("RIGHT")]
        return self._dispatch(s)

    def _leaving(self, s, e):
        # From here until the battle has been judged, nothing is pressed
        # (except re-pressing A if the camp menu clearly ignored it).
        if self.raw == "white":
            self._goto("encounter")
            return [StartEncounter(self.raw_since)]
        if s == "camp_menu:leave" and e > 2.5:
            if self.tries < 2:
                self.tries += 1
                return [Press("A")]
            return self._stop("error", CONTROLLER_HELP)
        if s == "overworld" and e > 8:
            self.no_encounter += 1
            if self.no_encounter > 3:
                return self._stop("error", "He salido del campamento 4 veces y el Pokémon no aparece.")
            self._goto("open_menu")
            return [Press("X")]
        if s and s.startswith("battle"):
            return self._stop("check", "Ha empezado un combate sin el destello blanco que esperaba, "
                                       "así que no lo he analizado. No toco nada: míralo tú.")
        if e > 25:
            return self._stop("error", "Tras salir del campamento no ha pasado nada reconocible en 25 s.")

    def _encounter(self, s, e):
        return

    def encounter_result(self, result, t: float | None = None, state=None) -> list:
        """Called by the runner with encounter.Result once the battle menu is up; t is the time of
        the frame that finished it. Timers of the next phase count from there, not from the start
        of the battle (observe() is not called during the encounter, so self.t is stale)."""
        if self.phase != "encounter":
            return []
        if t is not None:
            self.t = max(self.t, t)
        if result.flee:
            self.flee_attempts = 0
            self._goto("flee")
            self.raw = None
            s = str(state) if state is not None else ""
            if s.startswith("battle_menu:"):
                # The judge has just seen this menu hold steady (MENU_CONFIRM): act on it now
                # instead of waiting for observe() to debounce it a second time.
                self.raw, self.raw_since = s, self.t
                return self._flee(s, 0.0) or []
            return []
        shiny_like = result.verdict.shiny or result.max_sparkle >= 1.0
        kind = "shiny" if shiny_like else "check"
        head = "¡Posible SHINY!" if shiny_like else "Encuentro distinto de lo normal."
        hint = (" Si has cambiado el Pokémon de cabeza o el idioma del juego, recalibra el perfil."
                if getattr(result, "recalibrate", False) else "")
        return self._stop(kind, f"{head} No toco nada. Motivo: {'; '.join(result.reasons)}.{hint}")

    def _flee(self, s, e):
        if s is None:
            if e > 10:
                return self._stop("check", "Esperaba el menú de combate y no aparece. No toco nada.")
            return
        if s == "battle_menu:run":
            self._goto("fleeing")
            return [Press("A")]
        if s.startswith("battle_menu:"):
            self.moves += 1
            if self.moves > 6:
                return self._stop("error", "No consigo llevar el cursor a HUIR.")
            # From LUCHAR, UP wraps round to HUIR (what PA does); if it didn't, walk down instead.
            if s == "battle_menu:fight" and self.moves == 1:
                return [Press("UP")]
            return [Press("DOWN")]
        if e > 10:
            return self._stop("check", f"Esperaba el menú de combate y veo '{s}'. No toco nada.")

    def _fleeing(self, s, e):
        if s == "overworld":
            self.recoveries = 0
            self.no_encounter = 0
            self._goto("open_menu")
            return [Counted(), Press("X")]
        if s and s.startswith("battle_menu:") and e > 1.5:
            self.flee_attempts += 1
            if self.flee_attempts >= 3:
                return self._stop("check", "No consigo huir del combate.")
            self._goto("flee")
            return self._flee(s, 0.0)
        if e > 20:
            return self._stop("error", "Tras huir no vuelvo al mapa.")

    def _stopped(self, s, e):
        return
