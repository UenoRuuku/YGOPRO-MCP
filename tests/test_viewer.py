import json
import secrets
import unittest

import httpx
from test_duel import monsters

from ygo.catalog import Catalog, paths
from ygo.match import Match
from ygo.server import application
from ygo.viewer import describe


class TestViewer(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog(*paths())
        cls.ids = monsters(cls.catalog)

    def setUp(self):
        self.match = Match(self.catalog)
        self.addCleanup(self.match.engine.close)
        self.players, self.viewers = [
            [secrets.token_urlsafe(32) for _ in range(2)] for _ in range(2)
        ]

    def client(self, watch=True):
        app = application(self.match, self.players, self.viewers if watch else [])
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        )

    async def test_optional_and_disjoint(self):
        with self.assertRaises(ValueError):
            application(self.match, self.players, self.players)
        async with self.client(False) as client:
            for key in self.players + self.viewers:
                response = await client.get(
                    "/watch", headers={"Authorization": f"Bearer {key}"}
                )
                self.assertEqual(response.status_code, 401)

    async def test_no_manual_commands(self):
        async with self.client() as client:
            viewer = {"Authorization": "Bearer " + self.viewers[0]}
            for path in ["/watch?seat=1", "/watch/1", "/mcp"]:
                self.assertNotEqual(
                    (await client.get(path, headers=viewer)).status_code, 200
                )
            self.assertEqual(
                (await client.post("/watch", headers=viewer)).status_code, 401
            )
            self.assertEqual(
                (
                    await client.get(
                        "/watch", headers={"Authorization": "Bearer " + self.players[0]}
                    )
                ).status_code,
                401,
            )
            self.assertEqual(
                (
                    await client.get(
                        "/watch",
                        headers={**viewer, "Origin": "http://untrusted.invalid"},
                    )
                ).status_code,
                401,
            )
            for tool in (
                "play",
                "surrender",
                "ready",
                "submit_deck",
                "my_deck",
                "duel_state",
            ):
                request = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": {}},
                }
                self.assertEqual(
                    (
                        await client.post("/mcp", headers=viewer, json=request)
                    ).status_code,
                    401,
                )
            self.assertFalse(any(self.match.ready))

    async def test_only_own_seat_and_completed_moves(self):
        async with self.client() as client:

            async def watch(seat):
                response = await client.get(
                    "/watch", headers={"Authorization": "Bearer " + self.viewers[seat]}
                )
                self.assertEqual(response.headers["cache-control"], "no-store")
                data = response.json()
                self.assertEqual(data["seat"], seat + 1)
                self.assertNotIn("prompt", data)
                self.assertNotIn("decision", response.text)
                describe(data)
                return data

            m = self.match
            for i in range(2):
                m.submit(i, self.ids[i * 40 : i * 40 + 40], [], [])
                self.assertNotIn("deck", await watch(i))
                m.lock(i)
            a = m.first
            prompt = m.state(a)["prompt"]
            idx = next(
                item["index"]
                for item in prompt["choices"]
                if item["action"] == "set_monster"
            )
            before = await watch(a)
            self.assertEqual(before["board"], m.state(a)["board"])
            self.assertNotIn("hand", before["board"]["opponent"])
            self.assertNotIn(prompt["decision"], json.dumps(before))
            m.play(a, prompt["decision"], [-1])
            self.assertEqual(before, await watch(a))
            m.play(a, prompt["decision"], [idx])
            m.play(a, m.prompt.id, [0])
            mine = await watch(a)
            other = await watch(1 - a)
            self.assertEqual(
                [x["moves"][0]["action"] for x in mine["actions"]],
                ["set_monster", "place"],
            )
            self.assertEqual(other["actions"], [])
            self.assertTrue(other["board"]["opponent"]["monsters"][0]["hidden"])
            self.assertNotIn("id", other["board"]["opponent"]["monsters"][0])
            self.assertIn("盖放怪兽", describe(mine)[1])
            m.finish(a)
            self.assertEqual((await watch(a))["result"], "win")
            self.assertEqual((await watch(1 - a))["result"], "loss")
