"""Single and Match YGOPro TCP client. Only the trusted launcher chooses a room."""

import argparse
import asyncio
import getpass
import logging
import secrets
import struct
import time
from contextlib import suppress
from pathlib import Path

from .board import Board
from .catalog import Catalog, paths
from .decision import Choices, Decision
from .match import PlayerSession
from .replay import VERSION, NetworkReplays
from .server import serve

logger = logging.getLogger(__name__)
# gframe/network.h. The 16-bit length includes the opcode but not the length.
RESPONSE, UPDATE_DECK, HAND_RESULT, TP_RESULT = 1, 2, 3, 4
PLAYER_INFO, JOIN_GAME, SURRENDER, TIME_CONFIRM, READY = 0x10, 0x12, 0x14, 0x15, 0x22
HS_START = 0x25
GAME_MSG, ERROR_MSG, SELECT_HAND, SELECT_TP = 1, 2, 3, 4
CHANGE_SIDE, WAITING_SIDE, REPLAY = 7, 8, 0x17
TYPE_CHANGE, DUEL_START, DUEL_END, TIME_LIMIT, PLAYER_CHANGE = (
    0x13,
    0x15,
    0x16,
    0x18,
    0x21,
)
DECISIONS = {
    10,
    11,
    12,
    13,
    14,
    15,
    16,
    18,
    19,
    20,
    22,
    23,
    24,
    25,
    26,
    132,
    140,
    141,
    142,
    143,
}


def text_field(value):
    data = value.encode("utf-16-le")
    if len(data) > 38 or "\0" in value:
        raise ValueError("Expected at most 19 UTF-16 code units without NUL")
    return data.ljust(40, b"\0")


def frame(op, data=b""):
    return struct.pack("<HB", len(data) + 1, op) + data


async def receive(reader):
    (length,) = struct.unpack("<H", await reader.readexactly(2))
    if not length:
        raise ValueError("empty frame")
    data = await reader.readexactly(length)
    return data[0], data[1:]


class Opening(Choices):
    encoding = "single"

    def __init__(self, op):
        self.id = secrets.token_urlsafe(16)
        self.details = {"min": 1, "max": 1}
        self.op = HAND_RESULT if op == SELECT_HAND else TP_RESULT
        options = (
            [("scissors", 1), ("rock", 2), ("paper", 3)]
            if op == SELECT_HAND
            else [("go_first", 1), ("go_second", 0)]
        )
        self.entries = [({"action": name}, value) for name, value in options]

    def encode(self, indices):
        if (
            len(indices) != 1
            or type(indices[0]) is not int
            or not 0 <= indices[0] < len(self.entries)
        ):
            raise ValueError
        return bytes([self.entries[indices[0]][1]])


class OnlinePlayer(PlayerSession):
    def __init__(
        self, catalog, host, port=7911, name="Agent", password="", *, replay_dir=None
    ):
        super().__init__(catalog, 1)
        self.host, self.port = host, port
        self.hello = frame(PLAYER_INFO, text_field("[AI] " + name)) + frame(
            JOIN_GAME, struct.pack("<H2xI", VERSION, 0) + text_field(password)
        )
        self.phase = "connecting"
        self.writer = self.task = self.board = self.lobby_seat = None
        self.opponent_ready = False
        self.is_host = self.ready_confirmed = self.start_sent = False
        self.pending = self.deadline = self.error = None
        self.conceding = False
        self.room = None
        self.match_mode = False
        self.games = []
        self.match_kill = False
        self.previous = None
        self.replays = NetworkReplays(replay_dir) if replay_dir else None

    async def start(self):
        self.task = asyncio.create_task(self.run())

    async def close(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    def stop(self, reason):
        self.phase = "stopped"
        self.error = reason
        self.prompt = self.pending = None
        self.replays = None
        logger.warning("YGOPro: %s", reason)

    async def run(self):
        try:
            async with asyncio.timeout(15):
                reader, self.writer = await asyncio.open_connection(
                    self.host, self.port
                )
                self.writer.write(self.hello)
                self.hello = None
                await self.writer.drain()
                while self.phase == "connecting":
                    self.handle(*await receive(reader))
            while self.phase not in ("finished", "stopped"):
                if self.phase == "game_over":
                    async with asyncio.timeout(15):
                        packet = await receive(reader)
                else:
                    packet = await receive(reader)
                self.handle(*packet)
                if self.phase not in ("finished", "stopped"):
                    await self.writer.drain()
        except TimeoutError:
            if self.phase == "game_over" and not self.match_mode:
                self.finish_series()
            else:
                self.stop(
                    "result_timeout" if self.phase == "game_over" else "join_timeout"
                )
        except (OSError, asyncio.IncompleteReadError):
            if self.phase == "game_over" and not self.match_mode:
                self.finish_series()
            else:
                self.stop("connection_lost")
        except (ValueError, struct.error, KeyError, IndexError, TypeError):
            self.stop("incompatible_packet")
        finally:
            if self.phase not in ("finished", "stopped"):
                self.stop("connection_closed")
            if self.writer:
                self.writer.close()
                with suppress(OSError):
                    await self.writer.wait_closed()

    def state(self, seat):
        state = {"status": self.phase}
        if self.match_mode:
            state["match"] = {
                "game": len(self.games)
                + int(self.phase not in ("game_over", "finished", "stopped")),
                "wins": self.games.count("win"),
                "losses": self.games.count("loss"),
                "draws": self.games.count("draw"),
                "games": list(self.games),
            }
        if self.error:
            state["reason"] = self.error
            if self.error == "deck_rejected":
                state["deck_error"] = self.deck_error
        if self.phase == "finished":
            state["result"] = self.result
        elif self.phase == "building":
            state.update(
                ready=self.ready[0], opponent_ready=self.opponent_ready, room=self.room
            )
        elif self.phase == "siding":
            state.update(ready=self.ready[0], room=self.room)
            if self.board:
                state["last_board"] = self.board.view()
        elif self.phase in ("opening", "playing"):
            if self.board:
                state["board"] = self.board.view()
            if self.prompt:
                state["prompt"] = self.prompt.public()
                if self.deadline is not None:
                    state["seconds_left"] = max(
                        0, int(self.deadline - time.monotonic())
                    )
        return state

    def lock(self, seat):
        if (
            self.phase not in ("building", "siding")
            or self.ready[seat]
            or not self.decks[seat]
        ):
            return {"error": "not_available"}
        main, extra, side = self.decks[seat]
        cards = main + extra + side
        payload = struct.pack(
            f"<II{len(cards)}I", len(main) + len(extra), len(side), *cards
        )
        # The deck update alone confirms sideboarding. HS_READY is lobby-only.
        self.writer.write(
            frame(UPDATE_DECK, payload)
            + (frame(READY) if self.phase == "building" else b"")
        )
        self.ready[0] = True
        self.error = None
        return self.state(seat)

    def surrender(self, seat):
        if self.phase == "playing" and not self.conceding:
            self.conceding = True
            self.prompt = self.pending = None
            self.writer.write(frame(SURRENDER))
        return self.state(seat)

    def play(self, seat, decision, indices):
        prompt = self.prompt
        if not prompt or decision != prompt.id:
            return {"error": "not_available"}
        try:
            reply = prompt.encode(indices)
            if isinstance(reply, int):
                reply = struct.pack("<I", reply & 0xFFFFFFFF)
            if not 1 <= len(reply) <= 255:
                raise ValueError
        except (ValueError, TypeError, OverflowError, struct.error):
            return {"error": "invalid_selection"}
        self.prompt = self.deadline = self.error = None
        if isinstance(prompt, Opening):
            self.writer.write(frame(prompt.op, reply))
            self.record_action(0, 0, prompt, indices)
        else:
            self.pending = (prompt, indices)
            self.writer.write(frame(RESPONSE, reply))
        return self.state(seat)

    def handle(self, op, data):
        if op == ERROR_MSG:
            kind, code = struct.unpack("<B3xI", data)
            if kind == 3 and self.phase == "siding" and self.ready[0]:
                self.decks[0] = self.previous
                self.ready[0] = False
                self.error = "side_rejected"
                return
            if kind == 2 and self.phase == "building":
                self.ready[0] = False
                self.ready_confirmed = self.start_sent = False
                self.error = "deck_rejected"
                self.deck_error = {
                    1: "banlist",
                    2: "ocg_only",
                    3: "tcg_only",
                    4: "unknown_card",
                    5: "copy_limit",
                    6: "main_size",
                    7: "extra_size",
                    8: "side_size",
                    9: "unavailable",
                }.get(code >> 28, "invalid_deck")
                logger.warning("Deck rejected by server (category %d)", code >> 28)
                return
            return self.stop(
                {1: "join_rejected", 4: "version_mismatch"}.get(kind, "server_error")
            )
        if op == JOIN_GAME and self.phase == "connecting":
            banlist, rule, mode, master, _, _, lp, hand, draw, timer = struct.unpack(
                "<I5B3xiBBH", data
            )
            if mode not in (0, 1):
                return self.stop("unsupported_room_mode")
            self.match_mode = mode == 1
            self.room = {
                "banlist_hash": banlist,
                "card_pool": rule,
                "master_rule": master,
                "start_lp": lp,
                "start_hand": hand,
                "draw": draw,
                "time_limit": timer,
            }
        elif op == TYPE_CHANGE:
            lobby_seat = data[0] & 15
            if lobby_seat not in (0, 1):
                return self.stop("no_player_seat")
            if self.room is None or self.phase != "connecting":
                return self.stop("unexpected_seat_change")
            self.lobby_seat = lobby_seat
            self.is_host = data[0] >> 4 == 1
            self.phase = "building"
            mode = "Match" if self.match_mode else "single duel"
            print(f"YGOPro: joined {mode}. Waiting for deck.", flush=True)
        elif op == PLAYER_CHANGE and self.phase == "building":
            seat, status = divmod(data[0], 16)
            if seat == 1 - self.lobby_seat:
                self.opponent_ready = status == 9
            elif seat == self.lobby_seat:
                # lock() requests readiness. Wait for the server to accept it.
                self.ready_confirmed = status == 9 and self.ready[0]
                if status == 10:
                    self.ready[0] = False
            if not (self.ready_confirmed and self.opponent_ready):
                self.start_sent = False
            elif self.is_host and not self.start_sent:
                self.writer.write(frame(HS_START))
                self.start_sent = True
        elif (
            op == DUEL_START and self.phase in ("building", "siding") and self.ready[0]
        ):
            self.phase = "opening"
            self.previous = self.board = self.deadline = self.error = None
            self.prompt = self.pending = None
            self.actions[0] = []
            self.conceding = False
        elif op == CHANGE_SIDE:
            if not self.match_mode or self.phase != "game_over" or len(self.games) >= 3:
                return self.stop("unexpected_side_change")
            self.phase = "siding"
            self.previous = self.decks[0]
            self.ready[0] = False
        elif op == REPLAY:
            if self.phase == "game_over" and self.replays:
                self.replays.collect(len(self.games), data)
        elif op == DUEL_END:
            if self.phase != "game_over":
                return self.stop("ended_without_result")
            self.finish_series()
        elif op in (SELECT_HAND, SELECT_TP) and self.phase == "opening":
            self.prompt = Opening(op)
        elif op == TIME_LIMIT and self.phase == "playing":
            player, seconds = struct.unpack("<BxH", data)
            if player == self.board.me:
                self.deadline = time.monotonic() + seconds
                self.writer.write(frame(TIME_CONFIRM))
        elif op == GAME_MSG:
            self.game(data)
        elif op in (WAITING_SIDE, 0x14):
            self.stop("ended_without_result")
        # Never forward room names, chat or replay packets to MCP.

    def finish_series(self):
        wins = self.games.count("win")
        losses = self.games.count("loss")
        if self.match_kill:
            self.result = self.games[-1]
        else:
            self.result = (
                "win" if wins > losses else "loss" if losses > wins else "draw"
            )
        self.phase = "finished"
        if self.replays:
            self.replays.save(len(self.games))
            self.replays = None

    def game(self, packet):
        kind = packet[0]
        if kind == 4 and self.phase == "opening":
            # MSG_START assigns a new index after the first player is chosen.
            self.board = Board(self.catalog, packet)
            self.phase = "playing"
            self.prompt = None
            return
        if kind == 5 and self.phase in ("opening", "siding") and packet[2] == 4:
            # A player left before MSG_START, so the lobby numbering still applies.
            self.games.append("win" if packet[1] == self.lobby_seat else "loss")
            self.match_kill = True
            self.phase = "game_over"
            self.prompt = self.error = None
            return
        if self.phase != "playing":
            raise ValueError("unexpected game message")
        if self.pending:
            prompt, indices = self.pending
            self.pending = None
            if kind == 1:  # MSG_RETRY follows a fresh time limit, not a new prompt.
                prompt.id = secrets.token_urlsafe(16)
                self.prompt = prompt
                self.error = "invalid_selection"
                return
            self.record_action(0, self.board.turn, prompt, indices)
        if kind == 5:
            _, winner, reason = struct.unpack("<BBB", packet)
            self.games.append(
                "draw" if winner > 1 else ("win" if winner == self.board.me else "loss")
            )
            self.match_kill |= reason == 4
            self.phase = "game_over"
            self.prompt = self.error = self.deadline = None
            if not self.match_mode and not self.replays:
                self.finish_series()
        elif kind == 170:
            self.match_kill = True
        elif self.conceding:
            return
        elif kind == 1:
            self.stop("unexpected_retry")
        elif kind in DECISIONS:
            if packet[2 if kind == 23 else 1] != self.board.me or self.prompt:
                return self.stop("unexpected_prompt")
            self.prompt = Decision(packet, self.board.view(), self.catalog)
            if kind == 16 and packet[2] == 0:
                self.writer.write(frame(RESPONSE, struct.pack("<i", -1)))
                self.prompt = None
        elif kind in (8, 161, 162):
            self.stop("unsupported_mode")
        elif kind in range(10, 30) or kind in range(140, 150):
            self.stop("unknown_decision")
        else:
            self.board.update(packet)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?")
    parser.add_argument("--port", type=int, default=7911)
    parser.add_argument("--name", default="Agent")
    parser.add_argument(
        "--password", action="store_true", help="Prompt for room password"
    )
    parser.add_argument("--watch", action="store_true")
    parser.add_argument(
        "--replay-dir", type=Path, help="Save server YRP2 files after the match ends"
    )
    parser.add_argument("--mcp-port", type=int, default=8765)
    args = parser.parse_args()
    host = args.host or input("YGOPro host [127.0.0.1] > ").strip() or "127.0.0.1"
    try:
        port = (
            args.port
            if args.host
            else int(input(f"Room port [{args.port}] > ").strip() or args.port)
        )
        if not 0 < port <= 65535 or not 0 < args.mcp_port <= 65535:
            raise ValueError("Invalid port")
        password = (
            getpass.getpass("Room password [Enter if empty] > ")
            if args.password or not args.host
            else ""
        )
        player = OnlinePlayer(
            Catalog(*paths()),
            host,
            port,
            args.name,
            password,
            replay_dir=args.replay_dir,
        )
    except ValueError as exc:
        parser.error(str(exc))
    serve(player, args.watch, args.mcp_port)


if __name__ == "__main__":
    main()
