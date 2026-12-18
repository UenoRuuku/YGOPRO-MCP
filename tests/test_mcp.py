import asyncio
import json
import logging
import secrets
import socket
import sys
import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from test_duel import monsters
from test_replay import read_replay

from ygo.catalog import ROOT, Catalog, paths
from ygo.match import Match
from ygo.server import application


class TestMCP(unittest.IsolatedAsyncioTestCase):
    async def test_separate_clients(self):
        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        keys = [secrets.token_urlsafe(32) for _ in range(2)]
        cat = Catalog(*paths())
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        match = Match(cat, replay_dirs=(output,))
        server = uvicorn.Server(
            uvicorn.Config(
                application(match, keys), log_level="error", access_log=False
            )
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(30):
                    while not server.started:
                        if task.done():
                            await task
                        await asyncio.sleep(0.01)
                    await self.exercise(keys, cat, port)
                    (replay,) = output.glob("*.yrp")
                    self.assertIn("-surrender-", replay.name)
                    self.assertTrue(read_replay(replay)["responses"])
            finally:
                server.should_exit = True
                await task

    async def exercise(self, keys, cat, port):
        url = f"http://127.0.0.1:{port}/mcp"
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(httpx.AsyncClient(trust_env=False))
            for headers in [
                {},
                {"Authorization": "Bearer invalid"},
                {
                    "Origin": "http://untrusted.invalid",
                    "Authorization": f"Bearer {keys[0]}",
                },
            ]:
                self.assertEqual(
                    (await client.post(url, headers=headers)).status_code, 401
                )
            client.headers["Authorization"] = f"Bearer {keys[0]}"
            read, write, _ = await stack.enter_async_context(
                streamable_http_client(url, http_client=client)
            )
            one = await stack.enter_async_context(ClientSession(read, write))
            await one.initialize()
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "stdio_player.py")],
                env={"YGO_PLAYER_TOKEN": keys[1], "YGO_REFEREE_PORT": str(port)},
            )
            rd, wr = await stack.enter_async_context(stdio_client(params))
            two = await stack.enter_async_context(ClientSession(rd, wr))
            await two.initialize()
            sessions = [one, two]
            tools = (await two.list_tools()).tools
            self.assertEqual(
                {t.name for t in tools},
                {
                    "search_cards",
                    "card_image",
                    "submit_deck",
                    "my_deck",
                    "ready",
                    "duel_state",
                    "play",
                    "surrender",
                },
            )

            async def call(i, tool, **kwargs):
                result = await sessions[i].call_tool(tool, kwargs)
                self.assertFalse(result.isError, result.content[0])
                return json.loads(result.content[0].text)

            ids = monsters(cat)
            image = await two.call_tool("card_image", {"card_id": 89631139})
            self.assertEqual(image.content[0].type, "image")
            self.assertEqual(
                (await call(0, "search_cards", query="89631139"))["cards"][0]["id"],
                89631139,
            )
            for i in (0, 1):
                self.assertIsNone((await call(i, "my_deck"))["deck"])
                result = await call(
                    i, "submit_deck", main=ids[i * 40 : i * 40 + 40], extra=[], side=[]
                )
                self.assertEqual(result["deck"]["main"], ids[i * 40 : i * 40 + 40])
                await call(i, "ready")
            first = await call(0, "duel_state")
            active = 0 if "prompt" in first else 1
            other = 1 - active
            prompt = (await call(active, "duel_state"))["prompt"]
            self.assertNotIn("prompt", await call(other, "duel_state"))
            index = next(
                c["index"] for c in prompt["choices"] if c["action"] == "summon"
            )
            play = {"decision": prompt["decision"], "indices": [index]}
            self.assertIn("error", await call(other, "play", **play))
            self.assertIn("prompt", await call(active, "play", **play))
            self.assertIn("error", await call(active, "play", **play))
            self.assertEqual((await call(other, "surrender"))["result"], "loss")
            self.assertEqual((await call(active, "duel_state"))["result"], "win")
