"""Read the on-disk client format independently of the recorder."""

import io
import json
import lzma
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_duel import monsters

from ygo.catalog import Catalog, paths
from ygo.engine import Engine
from ygo.match import Match
from ygo.replay import Replay


def read_replay(path):
    raw = path.read_bytes()
    magic, version, flags, _, size, _ = struct.unpack_from("<4s5I", raw)
    assert (magic, version, flags) == (b"yrp2", 0x1362, 0x11)
    assert raw[24] == 93 and raw[31] == 4 and raw[64] == 1
    payload = lzma.decompress(
        raw[80:],
        format=lzma.FORMAT_RAW,
        filters=[
            {
                "id": lzma.FILTER_LZMA1,
                "dict_size": int.from_bytes(raw[25:29], "little"),
                "lc": 3,
                "lp": 0,
                "pb": 2,
            }
        ],
    )
    assert len(payload) == size
    stream = io.BytesIO(payload)
    names = [stream.read(40).decode("utf-16le").rstrip("\0") for _ in range(2)]
    params = struct.unpack("<4I", stream.read(16))
    assert params == (8000, 5, 1, 5 << 16)
    piles = []
    for _ in range(4):
        count = int.from_bytes(stream.read(4), "little")
        piles.append(list(struct.unpack(f"<{count}I", stream.read(count * 4))))
    responses = []
    while length := stream.read(1):
        value = stream.read(length[0])
        assert value and len(value) == length[0]
        responses.append(value)
    return {
        "names": names,
        "seed": raw[32:64],
        "params": params,
        "piles": piles,
        "responses": responses,
    }


def replay_to_win(catalog, recording):
    # ReplayMode reads every response as bytes, including signed ints and empty chains.
    engine = Engine(catalog)
    try:
        lib = engine.lib
        handle = engine.handle = lib.create_duel_v2(recording["seed"])
        lp, hand, draw, options = recording["params"]
        for side in (0, 1):
            lib.set_player_info(handle, side, lp, hand, draw)
            for index, zone in enumerate((1, 64)):
                for code in recording["piles"][side * 2 + index]:
                    lib.new_card(handle, code, side, side, zone, 0, 8)
        lib.start_duel(handle, options)
        packet = engine.advance()
        for response in recording["responses"]:
            assert packet[0] not in (1, 5)
            packet = engine.advance(response)
        assert packet[0] == 5 and len(packet) == 3
        return packet[1]
    finally:
        engine.close()


class TestReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog(*paths())
        cls.ids = monsters(cls.catalog)

    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.match = Match(self.catalog, replay_dirs=(self.output,))
        self.addCleanup(self.match.engine.close)

    def start(self):
        for i in range(2):
            deck = self.match.submit(
                i, self.ids[i * 40 : i * 40 + 40], [84815190, 50954680], []
            )
            self.assertIn("deck", deck)
            self.match.lock(i)
        self.assertEqual(self.match.phase, "playing")
        self.assertEqual(list(self.output.glob("*.yrp")), [])
        return self.match.first

    def test_order_seed_visibility_and_retry(self):
        seed = bytes(range(32))
        with (
            patch("ygo.engine.secrets") as rng,
            patch("ygo.match.secrets.randbelow", return_value=1),
        ):
            rng.token_bytes.return_value = seed
            rng.SystemRandom.return_value.shuffle.side_effect = list.reverse
            first = self.start()
        self.assertEqual(first, 1)
        m = self.match
        before = bytes(m._replay.body)
        token = m.prompt.id
        with patch.object(m.engine, "advance", return_value=b"\x01"):
            self.assertIn("error", m.play(first, token, [0]))
        self.assertNotEqual(token, m.prompt.id)
        self.assertIn("error", m.play(first, token, [0]))
        self.assertEqual(before, bytes(m._replay.body))
        self.assertFalse(list(self.output.iterdir()))
        m.finish(0, surrendered=True)
        (path,) = self.output.iterdir()
        replay = read_replay(path)
        self.assertEqual(replay["names"], ["Agent 2", "Agent 1"])
        self.assertEqual(replay["seed"], seed)
        self.assertEqual(
            replay["piles"],
            [
                self.ids[40:80][::-1],
                [50954680, 84815190],
                self.ids[:40][::-1],
                [50954680, 84815190],
            ],
        )
        self.assertNotIn(token.encode(), path.read_bytes())
        for i in range(2):
            text = json.dumps([m.state(i), m.watch(i), m.deck(i)])
            self.assertNotIn(path.name, text)
            self.assertNotIn("seed", text)
        self.assertIsNone(m._replay)

    def test_fallback_and_save_failure_do_not_affect_result(self):
        blocked = self.output / "file"
        blocked.touch()
        self.match.replay_dirs = (blocked, self.output / "fallback")
        a = self.start()
        with self.assertLogs("ygo.replay", "WARNING"):
            self.match.finish(a)
        self.assertEqual(len(list((self.output / "fallback").glob("*.yrp"))), 1)
        self.assertEqual(self.match.state(a)["result"], "win")
        self.match = Match(self.catalog, replay_dirs=(blocked,))
        self.addCleanup(self.match.engine.close)
        a = self.start()
        with self.assertLogs("ygo.replay", "ERROR"):
            self.match.finish(a)
        self.assertEqual(self.match.state(a)["result"], "win")
        self.assertFalse(list(self.output.glob("*.yrp")))

    def test_stopped_discards_recording(self):
        first = self.start()
        with patch.object(self.match.engine, "advance", side_effect=RuntimeError):
            result = self.match.play(first, self.match.prompt.id, [0])
        self.assertEqual(result, {"status": "stopped"})
        self.assertIsNone(self.match._replay)
        self.assertFalse(list(self.output.iterdir()))

    def test_replay_limits(self):
        replay = Replay(0, bytes(32), [[]] * 4, (8000, 5, 1, 5 << 16))
        replay.append(-1)
        self.assertEqual(replay.body[-5:], b"\x04" + b"\xff" * 4)
        for invalid in (b"", bytes(256)):
            with self.assertRaises(ValueError):
                replay.append(invalid)
        replay.body = bytearray(0x80000)
        with self.assertRaises(ValueError):
            replay.append(0)
