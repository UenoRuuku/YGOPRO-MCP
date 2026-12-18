"""One two-seat single duel. All calls run on the same event loop without awaits."""

import logging
import secrets
from collections import Counter

from .decision import Decision
from .engine import DUEL_PARAMETERS, Engine
from .replay import Replay

logger = logging.getLogger(__name__)


class PlayerSession:
    """Only the seats served by this MCP process, never remote opponents."""

    def __init__(self, catalog, seats):
        self.catalog = catalog
        self.seats = seats
        self.decks = [None] * seats
        self.ready = [False] * seats
        self.actions = [[] for _ in range(seats)]
        self.prompt = None

    def submit(self, seat, main, extra, side):
        if self.phase not in ("building", "siding") or self.ready[seat]:
            return {"error": "deck_locked"}
        if self.phase == "siding":
            current = self.decks[seat]
            proposed = (main, extra, side)
            if any(len(a) != len(b) for a, b in zip(current, proposed)):
                return {"error": "keep_each_pile_size"}
            if Counter(card for pile in current for card in pile) != Counter(
                main + extra + side
            ):
                return {"error": "keep_registered_cards"}
        errors = self.catalog.validate(main, extra, side)
        if errors:
            return {"errors": errors, "format": self.catalog.format}
        self.decks[seat] = tuple(tuple(pile) for pile in (main, extra, side))
        return self.deck(seat)

    def deck(self, seat):
        deck = self.decks[seat]
        return {
            "format": self.catalog.format,
            "locked": self.ready[seat],
            "deck": dict(zip(("main", "extra", "side"), deck)) if deck else None,
        }

    def watch(self, seat):
        state = self.state(seat)
        return dict(
            seat=seat + 1,
            actions=self.actions[seat],
            **{
                k: state[k]
                for k in ("status", "board", "ready", "result", "match")
                if k in state
            },
        )

    def record_action(self, seat, turn, prompt, indices):
        if prompt.encoding in ("announce", "counters"):
            moves = [{"action": prompt.entries[0][0]["action"]}]
        else:
            moves = [
                {
                    key: item[key]
                    for key in ("action", "name", "zone", "slot", "side")
                    if key in item
                }
                for item in (prompt.entries[i][0] for i in indices)
            ]
        self.actions[seat].append({"turn": turn, "moves": moves})
        self.actions[seat] = self.actions[seat][-24:]


class Match(PlayerSession):
    def __init__(self, catalog, *, replay_dirs=()):
        super().__init__(catalog, 2)
        self.replay_dirs = replay_dirs
        self._replay = None
        self.engine = Engine(catalog)
        self.phase = "building"
        self.first = None
        self.winner = None

    async def start(self):
        pass

    async def close(self):
        self.engine.close()

    def surrender(self, seat):
        if self.phase == "playing":
            self.finish(1 - seat, surrendered=True)
        return self.state(seat)

    def lock(self, seat):
        if not self.decks[seat] or self.ready[seat]:
            return {"error": "not_available"}
        self.ready[seat] = True
        if all(self.ready):
            self.first = secrets.randbelow(2)
            self.phase = "playing"
            self.step()
        return self.state(seat)

    def step(self, response=None):
        try:
            if response is None:
                seed, piles = self.engine.start(
                    [self.decks[self.first], self.decks[1 - self.first]]
                )
                if self.replay_dirs:
                    self._replay = Replay(self.first, seed, piles, DUEL_PARAMETERS)
            for _ in range(1000):
                packet = self.engine.advance(response)
                if packet == b"\x01" and self.prompt:
                    self.prompt.id = secrets.token_urlsafe(16)
                    return "invalid_selection"
                # Record accepted replies only, including automatic empty-chain passes.
                if self._replay is not None and response is not None:
                    try:
                        self._replay.append(response)
                    except ValueError as exc:
                        self._replay = None
                        logger.error("Recording disabled: %s", exc)
                if packet[0] == 5 and len(packet) == 3:
                    self.finish(self.first ^ packet[1] if packet[1] in (0, 1) else None)
                    return
                if packet[0] == 16 and len(packet) == 12 and packet[2] == 0:
                    response = -1
                    continue
                self.boards = [self.engine.view(i) for i in range(2)]
                player = packet[2 if packet[0] == 23 else 1]
                self.prompt = Decision(packet, self.boards[player], self.catalog)
                return
            raise RuntimeError
        except Exception:  # noqa: BLE001 - never expose native errors to either player
            self._replay = None
            self.phase = "stopped"
            self.prompt = None
            self.engine.close()

    def finish(self, winner, *, surrendered=False):
        self.winner = winner
        self.phase = "finished"
        self.prompt = None
        self.engine.close()
        replay, self._replay = self._replay, None
        if replay is not None:
            try:
                replay.save(self.replay_dirs, winner, surrendered)
            except Exception:  # A recording failure cannot change the verdict.
                logger.exception("Failed to save YGOPro replay")

    def state(self, seat):
        result = {"status": self.phase}
        if self.phase == "building":
            result.update(ready=self.ready[seat], opponent_ready=self.ready[1 - seat])
        elif self.phase == "finished":
            result["result"] = (
                "draw"
                if self.winner is None
                else ("win" if seat == self.winner else "loss")
            )
        elif self.phase == "playing":
            viewer = seat ^ self.first
            result["board"] = self.boards[viewer]
            if self.prompt.player == viewer:
                result["prompt"] = self.prompt.public()
        return result

    def play(self, seat, decision, indices):
        if (
            self.phase != "playing"
            or self.prompt.player != seat ^ self.first
            or decision != self.prompt.id
        ):
            return {"error": "not_available"}
        try:
            response = self.prompt.encode(indices)
        except (ValueError, TypeError, OverflowError):
            return {"error": "invalid_selection"}
        prompt = self.prompt
        turn = self.boards[prompt.player]["turn"]
        error = self.step(response)
        if not error and self.phase != "stopped":
            self.record_action(seat, turn, prompt, indices)
        result = self.state(seat)
        if error:
            result["error"] = error
        return result
