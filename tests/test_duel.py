import json
import struct
import unittest
from unittest.mock import patch

from ygo.catalog import Catalog, paths
from ygo.decision import Decision
from ygo.match import Match


def monsters(catalog):
    return [
        i
        for i, x in catalog.cards.items()
        if x["ot"] & 1
        and x["type"] == 17
        and 1500 <= x["atk"] <= 2000
        and x["level"] <= 4
        and catalog.limit(i) == 3
    ][:80]


class TestDuel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog(*paths())
        cls.ids = monsters(cls.catalog)

    def setUp(self):
        self.match = Match(self.catalog)
        self.addCleanup(self.match.engine.close)

    def start(self, deck=None):
        m = self.match
        for i in (0, 1):
            cards = deck or self.ids[i * 40 : i * 40 + 40]
            self.assertIn("deck", m.submit(i, cards, [], []))
            m.lock(i)
        self.assertEqual(m.phase, "playing")
        return m.first

    def act(self, seat, action):
        p = self.match.state(seat)["prompt"]
        index = next(c["index"] for c in p["choices"] if c["action"] == action)
        result = self.match.play(seat, p["decision"], [index])
        self.assertNotIn("error", result)
        self.assertNotEqual(result["status"], "stopped")
        return result

    def test_hidden_cards_and_replay(self):
        m = self.match
        a = self.start()
        b = 1 - a
        before = m.state(a)
        p = before["prompt"]
        self.assertNotIn("prompt", m.state(b))
        self.assertNotIn("hand", m.state(b)["board"]["opponent"])
        self.assertNotIn("deck", before["board"]["me"])
        self.assertEqual(len(before["board"]["me"]["hand"]), 5)
        self.assertEqual(before["board"]["me"]["deck_count"], 35)
        self.assertIn("error", m.submit(a, self.ids[:40], [], []))
        self.assertIn("error", m.play(b, p["decision"], [0]))
        for bad in ([-1], [999], [0, 0], [], [True]):
            self.assertIn("error", m.play(a, p["decision"], bad))
        self.assertEqual(before, m.state(a))
        self.act(a, "set_monster")
        self.assertIn("error", m.play(a, p["decision"], [0]))
        self.act(a, "place")
        mine = m.state(a)["board"]["me"]["monsters"][0]
        theirs = m.state(b)["board"]["opponent"]["monsters"][0]
        self.assertIn("id", mine)
        self.assertEqual(set(theirs), {"hidden", "slot", "face_up", "stance"})
        for code in m.decks[a][0]:
            self.assertNotIn(str(code), json.dumps(m.state(b)))

    def test_real_engine_win(self):
        a = self.start()
        m = self.match
        for _ in range(80):
            if m.phase == "finished":
                break
            who = m.prompt.player ^ a
            options = m.state(who)["prompt"]["choices"]
            prefs = (["summon", "battle", "attack", "place"] if who == a else []) + [
                "end_turn",
                "select",
                "pass",
            ]
            action = next(x for x in prefs if any(c["action"] == x for c in options))
            self.act(who, action)
        self.assertEqual(m.state(a).get("result"), "win")
        self.assertEqual(m.state(1 - a).get("result"), "loss")

    def test_original_lua_spell(self):
        # Last card in the fixture is on top. No production shuffle switch exists.
        with patch("secrets.SystemRandom.shuffle", lambda self, deck: None):
            a = self.start(self.ids[:39] + [19523799])
        self.act(a, "activate")
        self.act(a, "place")
        for _ in range(12):
            if self.match.boards[0]["opponent"]["lp"] == 7200:
                break
            who = self.match.prompt.player ^ a
            names = [x["action"] for x in self.match.state(who)["prompt"]["choices"]]
            self.act(who, "pass" if "pass" in names else "no")
        self.assertEqual(self.match.boards[0]["opponent"]["lp"], 7200)

    def test_search_and_mandatory_reveal(self):
        # Reinforcement of the Army: select from the deck, reveal only the chosen card.
        with patch("secrets.SystemRandom.shuffle", lambda self, deck: None):
            a = self.start(self.ids[:39] + [32807846])
        self.act(a, "activate")
        self.act(a, "place")
        m = self.match
        choices = m.state(a)["prompt"]["choices"]
        self.assertGreater(len(choices), 1)
        self.assertTrue(all(c["zone"] == "deck" and "slot" not in c for c in choices))
        ids = [c["id"] for c in choices]
        self.assertEqual(ids, sorted(ids))
        self.assertNotIn("prompt", m.state(1 - a))
        self.assertNotIn(str(ids[0]), json.dumps(m.state(1 - a)["board"]["opponent"]))
        self.act(a, "select")
        self.assertIn(ids[0], [c["id"] for c in m.state(a)["board"]["me"]["hand"]])
        seen = m.state(1 - a)["board"]["recent"]
        self.assertEqual(
            [e["cards"][0]["id"] for e in seen if e["event"] == "show_cards"], [ids[0]]
        )
        self.assertNotIn(str(ids[1]), json.dumps(seen))

    def test_deck_validator(self):
        validate = self.catalog.validate
        self.assertTrue(validate(self.ids[:39], [], []))
        self.assertTrue(validate(self.ids[:40], [self.ids[41]], []))
        self.assertTrue(validate(self.ids[:40], [], [self.ids[0]] * 3))
        self.assertTrue(validate(self.ids[:39] + [-1], [], []))
        banned = next(
            k
            for k, v in self.catalog.limits.items()
            if v == 0 and k in self.catalog.cards
        )
        self.assertTrue(validate(self.ids[:39] + [banned], [], []))
        self.assertFalse(validate(self.ids[:40], [], []))

    def test_choice_redaction(self):
        def target(code, zone, slot, side=1):
            return struct.pack("<IBBBB", code, side, zone, slot, 8)

        packet = (
            bytes([15, 0, 0, 1, 1, 4])
            + target(89631139, 4, 2)
            + target(89631139, 2, 5)
            + target(89631139, 1, 23)
            + target(46986414, 1, 34, 0)
        )
        board = {"opponent": {"monsters": [{"slot": 2, "hidden": True}]}}
        prompt = Decision(packet, board, self.catalog)
        choices = prompt.public()["choices"]
        self.assertNotIn("89631139", json.dumps(choices))
        self.assertTrue(
            all("slot" not in x for x in choices if x["zone"] in ("hand", "deck"))
        )
        chosen = next(x for x in choices if x.get("id") == 46986414)
        self.assertEqual(prompt.encode([chosen["index"]]), bytes([1, 3]))
        with self.assertRaises(ValueError):
            Decision(packet + b"garbage", board, self.catalog)
        with self.assertRaises(ValueError):
            Decision(b"\xff\x00", board, self.catalog)

    def test_set_message_never_includes_code(self):
        e = self.match.engine
        for kind in (54, 62):
            e.record(struct.pack("<BIBBBB", kind, 89631139, 0, 4, 2, 8))
        self.assertEqual(len(e.events[1]), 2)
        self.assertNotIn("89631139", json.dumps(e.events[1]))

    def test_private_reveal(self):
        e = self.match.engine
        e.record(bytes([31, 1, 0, 1]) + struct.pack("<IBBB", 89631139, 0, 1, 27))
        self.assertFalse(e.events[0])
        self.assertEqual(e.events[1][0]["cards"][0]["id"], 89631139)
        self.assertNotIn("slot", e.events[1][0]["cards"][0])
