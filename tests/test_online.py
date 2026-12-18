"""Wire-level fixtures for the pinned gframe/network.h and ocgcore/common.h."""

import asyncio
import json
import logging
import socket
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import httpx
import uvicorn
from test_duel import monsters

from ygo.board import Board
from ygo.catalog import Catalog, paths
from ygo.engine import DUEL_PARAMETERS
from ygo.online import OnlinePlayer, frame, receive
from ygo.replay import NetworkReplays, Replay
from ygo.runner import run_seat
from ygo.server import application
from ygo.viewer import describe

ROOM = struct.pack("<I5B3xiBBH", 123, 0, 0, 5, 0, 0, 8000, 5, 1, 180)
SECRET = 89631139


def start(player):
    return struct.pack("<BBBii4H", 4, player, 5, 8000, 8000, 40, 1, 40, 1)


def row(code, player, zone, pos):
    return struct.pack("<III4Bii", 24, 0x303, code, player, zone, 0, pos, 3000, 2500)


class TestOnline(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = Catalog(*paths())
        cls.main = monsters(cls.cat)[:40]

    def setUp(self):
        self.player = OnlinePlayer(self.cat, "127.0.0.1")
        self.player.writer = Mock()

    def test_board_privacy_and_cache(self):
        b = Board(self.cat, start(1))
        b.update(struct.pack("<BBBI", 90, 0, 1, SECRET))
        for zone in (1, 2, 4, 8, 32, 64):
            empty = struct.pack("<I", 4) * {4: 6, 8: 7}.get(zone, 0)
            b.update(bytes([6, 0, zone]) + row(SECRET, 0, zone, 8) + empty)
        b.update(bytes([6, 1, 1]) + row(SECRET, 1, 1, 8))
        side = b.view()["opponent"]
        self.assertEqual(side["hand_count"], 1)
        self.assertEqual(side["deck_count"], 39)
        self.assertEqual(side["extra_count"], 1)
        self.assertEqual(side["extra"], [])
        self.assertNotIn("hand", side)
        self.assertNotIn(str(SECRET), json.dumps(b.view()))
        self.assertNotIn("atk", side["monsters"][0])
        b.update(bytes([7, 0, 4, 0]) + row(SECRET, 0, 4, 1))
        b.update(bytes([7, 0, 4, 0]) + struct.pack("<III4B", 16, 3, SECRET, 0, 4, 0, 1))
        self.assertEqual(b.view()["opponent"]["monsters"][0]["atk"], 3000)
        b.update(struct.pack("<BI5B", 53, SECRET, 0, 4, 0, 1, 8))
        self.assertNotIn(str(SECRET), json.dumps(b.view()))
        b.update(struct.pack("<BI8BI", 50, SECRET, 0, 4, 0, 8, 0, 16, 0, 1, 0))
        self.assertEqual(b.view()["opponent"]["grave"][0]["id"], SECRET)
        b.update(struct.pack("<BI8BI", 50, SECRET, 0, 16, 0, 1, 0, 2, 1, 8, 0))
        self.assertNotIn(str(SECRET), json.dumps(b.view()))
        self.assertEqual(b.view()["opponent"]["hand_count"], 2)
        with self.assertRaises(ValueError):
            b.update(bytes([6, 0, 4]) + bytes(4))

    def test_mycard_code_only_single_updates_keep_hidden_cards_private(self):
        p = self.series()
        p.handle(1, struct.pack("<BBBI", 90, 1, 1, 0))
        p.handle(1, bytes([7, 1, 8, 2]) + row(0, 1, 8, 8))
        before = p.board.view()
        for zone, slot, count in ((2, 0, 16), (8, 2, 7)):
            for i in range(count):
                data = struct.pack("<III", 80, 1, SECRET if i % 2 else 0) + bytes(68)
                p.handle(1, bytes([7, 1, zone, slot]) + data)
        self.assertEqual(p.board.view(), before)
        for view in (p.state(0), p.watch(0)):
            self.assertNotIn(str(SECRET), json.dumps(view))
            self.assertEqual(view["status"], "playing")
        p.handle(1, struct.pack("<BBBI", 90, 0, 1, 0))
        p.handle(1, bytes([7, 0, 2, 0]) + struct.pack("<III", 12, 1, SECRET))
        self.assertEqual(p.board.view()["me"]["hand"][0]["id"], SECRET)
        with self.assertRaises(struct.error):
            p.handle(1, bytes([7, 1, 2, 0]) + struct.pack("<II", 8, 1))
        with self.assertRaises(ValueError):
            p.handle(1, bytes([6, 1, 2]) + struct.pack("<III", 12, 1, SECRET))

    def test_lobby_start_requires_host_and_both_confirmations(self):
        for role in (0, 1, 0x10, 0x11):
            p = OnlinePlayer(self.cat, "127.0.0.1")
            p.writer = Mock()
            p.handle(18, ROOM)
            p.handle(19, bytes([role]))
            own = (role & 1) << 4
            other = own ^ 16
            p.handle(33, bytes([other | 9]))
            p.submit(0, self.main, [], [])
            p.lock(0)
            self.assertEqual(p.writer.write.call_count, 1)
            p.writer.write.reset_mock()
            p.handle(33, bytes([other | 10]))
            p.handle(33, bytes([own | 9]))
            p.writer.write.assert_not_called()
            p.handle(33, bytes([other | 9]))
            p.handle(33, bytes([other | 9]))
            p.handle(33, bytes([own | 9]))
            if role & 16:
                p.writer.write.assert_called_once_with(frame(0x25))
            else:
                p.writer.write.assert_not_called()
            p.writer.write.reset_mock()
            p.handle(21, b"")
            p.handle(33, bytes([other | 9]))
            p.writer.write.assert_not_called()

    def test_shuffle_keeps_public_pendulums_and_battle_updates_only_face_up(self):
        b = Board(self.cat, start(0))
        b.update(struct.pack("<BI8BI", 50, 123, 1, 0, 0, 0, 1, 64, 1, 1, 0))
        b.update(struct.pack("<BBBII", 39, 1, 2, 0, 0))
        side = b.view()["opponent"]
        self.assertEqual(side["extra_count"], 2)
        self.assertEqual([c["id"] for c in side["extra"]], [123])
        for player, pos in [(0, 1), (1, 8)]:
            b.update(bytes([7, player, 4, 0]) + row(SECRET, player, 4, pos))
        b.update(
            bytes([111])
            + struct.pack("<3Bxiix", 0, 4, 0, 4000, 2500)
            + struct.pack("<3Bxiix", 1, 4, 0, 500, 600)
        )
        self.assertEqual(b.view()["me"]["monsters"][0]["atk"], 4000)
        self.assertNotIn("atk", b.view()["opponent"]["monsters"][0])

    def test_stats_during_chain_resolution(self):
        b = Board(self.cat, start(0))
        b.update(bytes([72, 1]))
        self.assertTrue(b.view()["stats_pending_refresh"])
        b.update(bytes([73, 1]))
        for player in (0, 1):
            b.update(bytes([6, player, 4]) + struct.pack("<I", 4) * 7)
        self.assertNotIn("stats_pending_refresh", b.view())
        b.update(struct.pack("<BI4B", 62, SECRET, 0, 4, 0, 1))
        b.update(bytes([7, 0, 4, 0]) + row(SECRET, 0, 4, 1))
        self.assertTrue(b.view()["stats_pending_refresh"])

    def test_reject_observer_tag_and_bad_version(self):
        for packets, reason in [
            ([(18, ROOM), (19, b"\x07")], "no_player_seat"),
            ([(18, ROOM[:5] + b"\x02" + ROOM[6:])], "unsupported_room_mode"),
            ([(2, struct.pack("<B3xI", 4, 0x1337))], "version_mismatch"),
        ]:
            p = OnlinePlayer(self.cat, "127.0.0.1")
            for op, data in packets:
                p.handle(op, data)
            self.assertEqual(p.state(0), {"status": "stopped", "reason": reason})
            self.assertIn("error", p.submit(0, self.main, [], []))
        with self.assertRaises(ValueError):
            application(self.player, ["seat", "extra"])

    def test_retry_and_surrender_require_authority(self):
        p = self.player
        p.phase = "opening"
        p.handle(1, start(1))
        p.handle(1, bytes([40, 0]))
        p.handle(1, bytes([13, 1, 0, 0, 0, 0]))
        first = p.prompt.id
        self.assertIn("error", p.play(0, first, [12]))
        self.assertNotIn("prompt", p.play(0, first, [0]))
        p.handle(1, b"\x01")
        self.assertNotEqual(p.prompt.id, first)
        self.assertIn("error", p.play(0, first, [0]))
        self.assertFalse(p.watch(0)["actions"])
        p.play(0, p.prompt.id, [1])
        p.handle(1, b"\x03")
        self.assertEqual(len(p.watch(0)["actions"]), 1)
        self.assertEqual(p.surrender(0)["status"], "playing")
        p.writer.write.assert_called_with(b"\x01\x00\x14")
        p.handle(1, b"\x05\x00\x00")
        self.assertEqual(p.state(0), {"status": "finished", "result": "loss"})

    def test_unexpected_seat(self):
        p = self.player
        p.phase = "opening"
        p.handle(1, start(1))
        p.handle(1, bytes([13, 0, 0, 0, 0, 0]))
        self.assertEqual(p.state(0)["status"], "stopped")
        self.assertNotIn("prompt", p.state(0))
        p.writer.write.assert_not_called()

    async def test_disconnect_and_invalid_frame(self):
        for data, reason in [
            (b"", "connection_lost"),
            (b"\x00\x00", "incompatible_packet"),
        ]:

            async def drop(reader, writer, payload=data):
                await reader.readexactly(94)
                writer.write(payload)
                writer.close()

            async with await asyncio.start_server(drop, "127.0.0.1", 0) as server:
                p = OnlinePlayer(
                    self.cat, "127.0.0.1", server.sockets[0].getsockname()[1]
                )
                await asyncio.wait_for(p.run(), 3)
                self.assertEqual(p.state(0), {"status": "stopped", "reason": reason})

    async def test_tcp_mcp_runner_and_readonly_viewer(self):
        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        connected = asyncio.Queue()
        room = await asyncio.start_server(
            lambda r, w: connected.put_nowait((r, w)), "127.0.0.1", 0
        )
        player = OnlinePlayer(
            self.cat, "127.0.0.1", room.sockets[0].getsockname()[1], password="private"
        )
        web = uvicorn.Server(
            uvicorn.Config(
                application(player, ["seat"], ["watch"]),
                log_level="error",
                access_log=False,
            )
        )
        calls = []
        main = self.main

        class Agent:
            async def ask(self, request):
                calls.append(request)
                state = request["state"]
                if state["status"] == "building":
                    return json.dumps({"main": main, "extra": [], "side": []})
                return json.dumps({"indices": [0]})

        async with (
            room,
            asyncio.timeout(15),
            httpx.AsyncClient(trust_env=False) as client,
        ):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                url = f"http://127.0.0.1:{port}"
                task = asyncio.create_task(web.serve(sockets=[sock]))
                jobs = []
                try:
                    r, w = await connected.get()
                    self.addCleanup(w.close)
                    while not web.started:
                        await asyncio.sleep(0.01)
                    self.assertEqual(
                        await r.readexactly(43),
                        b"\x29\x00\x10"
                        + "[AI] Agent".encode("utf-16-le").ljust(40, b"\0"),
                    )
                    self.assertEqual(
                        await r.readexactly(51),
                        b"\x31\x00\x12\x62\x13"
                        + bytes(6)
                        + "private".encode("utf-16-le").ljust(40, b"\0"),
                    )
                    w.write(b"\x15")
                    await w.drain()
                    w.write(
                        b"\0\x12"
                        + ROOM
                        + frame(19, b"\x11")
                        + frame(25, b"untrusted-chat")
                    )
                    jobs.append(
                        asyncio.create_task(
                            run_seat(
                                "seat",
                                port,
                                Agent(),
                                "",
                                poll=0.01,
                                report=lambda _: None,
                            )
                        )
                    )
                    for attempt in range(2):
                        self.assertEqual(
                            await receive(r), (2, struct.pack("<42I", 40, 0, *main))
                        )
                        self.assertEqual(await receive(r), (34, b""))
                        if not attempt:
                            w.write(
                                frame(33, b"\x1a")
                                + frame(2, struct.pack("<B3xI", 2, 1 << 28))
                            )
                    self.assertEqual(calls[1]["feedback"], "deck_rejected")
                    self.assertFalse(calls[1]["my_deck"]["locked"])
                    w.write(frame(33, b"\x09") + frame(33, b"\x19"))
                    self.assertEqual(await receive(r), (0x25, b""))
                    w.write(frame(21) + frame(3))
                    self.assertEqual(await receive(r), (3, b"\x01"))
                    w.write(frame(5, b"\x01\x01") + frame(3))
                    self.assertEqual(await receive(r), (3, b"\x01"))
                    w.write(frame(4))
                    self.assertEqual(await receive(r), (4, b"\x01"))
                    # Lobby seat 1 becomes first player, including time confirms.
                    w.write(
                        frame(1, start(0))
                        + frame(1, struct.pack("<BBBI", 90, 0, 1, main[0]))
                        + frame(1, struct.pack("<BBBI", 90, 1, 1, SECRET))
                        + frame(1, b"\x28\x01")
                        + frame(1, b"\x29\x04\x00")
                    )
                    w.write(
                        frame(24, struct.pack("<BxH", 1, 60))
                        + frame(24, struct.pack("<BxH", 0, 60))
                        + frame(1, bytes([16, 0]) + bytes(10))
                    )
                    self.assertEqual(await receive(r), (21, b""))
                    self.assertEqual(await receive(r), (1, b"\xff" * 4))
                    w.write(
                        frame(24, struct.pack("<BxH", 0, 59))
                        + frame(1, bytes([13, 0, 0, 0, 0, 0]))
                    )
                    self.assertEqual(await receive(r), (21, b""))
                    self.assertEqual(await receive(r), (1, struct.pack("<I", 1)))
                    headers = {"Authorization": "Bearer watch"}
                    view = (await client.get(url + "/watch", headers=headers)).json()
                    self.assertNotIn("prompt", view)
                    self.assertNotIn(str(SECRET), json.dumps(view))
                    self.assertTrue(describe(view)[0])
                    self.assertEqual(
                        (await client.post(url + "/mcp", headers=headers)).status_code,
                        401,
                    )
                    w.write(
                        frame(1, b"\x05\x00\x01")
                        + frame(23, b"untrusted-replay")
                        + frame(22)
                    )
                    self.assertEqual(
                        await jobs[0], {"status": "finished", "result": "win"}
                    )
                    self.assertEqual(len(calls), 6)
                    last = calls[-1]["state"]
                    self.assertEqual(last["board"]["me"]["hand"][0]["id"], main[0])
                    self.assertEqual(last["board"]["turn_player"], "opponent")
                    self.assertIn("seconds_left", last)
                    for value in [
                        "untrusted-chat",
                        "untrusted-replay",
                        "private",
                        str(SECRET),
                        '"decision"',
                    ]:
                        self.assertNotIn(value, json.dumps(calls))
                finally:
                    for job in jobs:
                        job.cancel()
                    await asyncio.gather(*jobs, return_exceptions=True)
                    web.should_exit = True
                    await task

    def series(self, output=None):
        p = OnlinePlayer(self.cat, "127.0.0.1", replay_dir=output)
        p.writer = Mock()
        p.handle(18, ROOM[:5] + b"\x01" + ROOM[6:])
        p.handle(19, b"\1")
        self.assertEqual(p.state(0)["match"]["game"], 1)
        self.assertIn("deck", p.submit(0, self.main, [84815190], [SECRET, 50954680]))
        p.lock(0)
        p.handle(21, b"")
        p.handle(1, start(0))
        return p

    def test_sideboard_exact_inventory_and_rejection(self):
        p = self.series()
        p.handle(1, b"\x05\x01\x01")
        self.assertEqual(p.state(0)["status"], "game_over")
        p.handle(7, b"")
        self.assertEqual(p.state(0)["match"]["game"], 2)
        self.assertNotIn("last_board", p.watch(0))
        self.assertNotIn("deck", p.watch(0))
        original = p.deck(0)
        self.assertFalse(original["locked"])
        self.assertIn("error", p.submit(0, self.main, [], [SECRET, 50954680, 84815190]))
        self.assertIn(
            "error", p.submit(0, self.main, [84815190], [self.main[0], 50954680])
        )
        self.assertIn("errors", p.submit(0, self.main, [SECRET], [84815190, 50954680]))
        self.assertEqual(p.deck(0), original)
        swapped = [SECRET, *self.main[1:]]
        self.assertIn(
            "deck", p.submit(0, swapped, [50954680], [self.main[0], 84815190])
        )
        p.writer.reset_mock()
        p.lock(0)
        p.writer.write.assert_called_once_with(
            frame(
                2,
                struct.pack("<45I", 41, 2, *swapped, 50954680, self.main[0], 84815190),
            )
        )
        self.assertIn("error", p.lock(0))
        self.assertIn("error", p.submit(0, self.main, [84815190], [SECRET, 50954680]))
        p.handle(2, struct.pack("<B3xI", 3, 0))
        self.assertEqual(p.deck(0), original)
        self.assertEqual(p.state(0)["reason"], "side_rejected")
        p.lock(0)
        p.handle(21, b"")
        p.handle(4, b"")
        self.assertNotIn("board", p.state(0))
        self.assertEqual(p.state(0)["prompt"]["choices"][0]["action"], "go_first")
        p.play(0, p.prompt.id, [1])
        p.handle(1, start(1))
        self.assertEqual(p.board.me, 1)
        self.assertEqual(p.board.turn, 0)

    def test_three_games_replays_only_after_match_end(self):
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        p = self.series(output)
        data = []
        for i, winner in enumerate([0, 0, 1]):
            if i:
                p.handle(7, b"")
                p.lock(0)
                p.handle(21, b"")
                p.handle(1, start(1))
            p.handle(1, bytes([5, winner, 1]))
            packet = Replay(
                0, bytes([i + 1]) * 32, [self.main, [], [SECRET], []], DUEL_PARAMETERS
            ).encode()
            data.append(packet)
            p.handle(23, b"garbage")
            p.handle(23, packet)
            p.handle(23, data[0])
            self.assertFalse(list(output.iterdir()))
            for view in (p.state(0), p.watch(0)):
                self.assertNotIn(str(SECRET), json.dumps(view))
                self.assertNotIn("result", view)
        p.handle(22, b"")
        self.assertEqual(p.state(0)["result"], "win")
        self.assertEqual(p.watch(0)["match"]["games"], ["win", "loss", "win"])
        self.assertEqual([f.read_bytes() for f in sorted(output.glob("*/*.yrp"))], data)

    def test_match_replays_batched_after_final_game(self):
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        p = self.series(output)
        p.handle(1, bytes([5, 0, 1]))
        p.handle(7, b"")
        p.lock(0)
        p.handle(21, b"")
        p.handle(1, start(0))
        p.handle(1, bytes([5, 0, 1]))
        packets = []
        for version in (0, 1):
            raw = bytearray(
                Replay(
                    0,
                    bytes([version]) * 32,
                    [self.main, [], [SECRET], []],
                    DUEL_PARAMETERS,
                ).encode()
            )
            raw[31] = 0  # older servers omit shuffle metadata
            raw[64] = version
            packets.append(bytes(raw))
            p.handle(23, bytes(raw))
            p.handle(23, bytes(raw))
            self.assertFalse(list(output.iterdir()))
            self.assertNotIn(str(SECRET), json.dumps(p.watch(0)))
        p.handle(22, b"")
        files = sorted(output.glob("*/*.yrp"))
        self.assertEqual([f.name for f in files], ["Game-1.yrp", "Game-2.yrp"])
        self.assertEqual([f.read_bytes() for f in files], packets)

    def test_network_replay_bounds_and_raw_body(self):
        replay = Replay(0, bytes(32), [self.main, [], self.main, []], DUEL_PARAMETERS)
        raw = replay.encode()
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        collector = NetworkReplays(output)
        for offset, value in [(31, 5), (64, 2), (24, 255), (28, 2), (18, 9)]:
            invalid = bytearray(raw)
            invalid[offset] = value
            collector.collect(1, bytes(invalid))
        collector.collect(1, raw[:-1])
        collector.collect(1, raw + b"junk")
        self.assertFalse(collector.packets)
        header = bytearray(raw[:80])
        header[8] = 0x10
        header[16:20] = bytes(4)
        packet = bytes(header + replay.body)
        collector.collect(2, packet[:-1])
        self.assertFalse(collector.packets)
        collector.collect(2, packet)
        collector.save(2)
        self.assertEqual(next(output.glob("*/Game-2.yrp")).read_bytes(), packet)

    def test_match_kill_and_draw(self):
        for kill in (False, True):
            p = self.series()
            p.handle(1, bytes([5, 0, 1]))
            p.handle(7, b"")
            p.lock(0)
            p.handle(21, b"")
            p.handle(1, start(0))
            if kill:
                p.handle(1, bytes([170, 1, 0, 0, 0]))
            p.handle(1, bytes([5, 1, 1]))
            if not kill:
                p.handle(7, b"")
                p.lock(0)
                p.handle(21, b"")
                p.handle(1, start(1))
                p.handle(1, bytes([5, 2, 1]))
            p.handle(22, b"")
            self.assertEqual(p.state(0)["result"], "loss" if kill else "draw")
