import asyncio
import json
import logging
import os
import secrets
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import uvicorn
from test_duel import monsters
from test_replay import read_replay, replay_to_win

from ygo.agent import Agent, AgentError
from ygo.catalog import Catalog, paths
from ygo.match import Match
from ygo.runner import action, drive, run_seat
from ygo.server import application

# Each invocation is a fresh process. It knows only the request and a test deck.
PLAYER = r"""
import json, os, sys
assert 'YGO_PLAYER_TOKEN' not in os.environ
req = json.load(sys.stdin.buffer)
state = req['state']
if state['status'] == 'building':
    assert not state['ready']
    if not req['searches']:
        print('{"query":"89631139"}')
    else:
        assert req['searches'][0]['result']['cards'][0]['id'] == 89631139
        print(json.dumps({'main':json.loads(sys.argv[1]),'extra':[],'side':[]}))
else:
    assert 'decision' not in state['prompt']
    assert 'hand' not in state['board']['opponent']
    assert req['my_deck']['locked']
    options = state['prompt']['choices']
    prefs = ['summon', 'battle', 'attack', 'place'] if req['strategy']=='attack' else []
    prefs += ['end_turn','select','pass']
    index = next(c['index'] for p in prefs for c in options if c['action']==p)
    print(json.dumps({'indices':[index]}))
"""


class TestRunner(unittest.IsolatedAsyncioTestCase):
    async def test_two_single_response_agents(self):
        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        keys = [secrets.token_urlsafe(32) for _ in range(2)]
        cat = Catalog(*paths())
        ids = monsters(cat)
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        match = Match(cat, replay_dirs=(output,))
        server = uvicorn.Server(
            uvicorn.Config(
                application(match, keys), log_level="error", access_log=False
            )
        )
        with socket.socket() as sock, tempfile.TemporaryDirectory() as tmp:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(45):
                    while not server.started:
                        if task.done():
                            await task
                        await asyncio.sleep(0.01)
                    jobs = []
                    for i in range(2):
                        command = [
                            sys.executable,
                            "-I",
                            "-c",
                            PLAYER,
                            json.dumps(ids[i * 40 : i * 40 + 40]),
                        ]
                        with patch.dict(os.environ, {"YGO_PLAYER_TOKEN": keys[i]}):
                            agent = Agent("bridge", tmp, command)
                        jobs.append(
                            run_seat(
                                keys[i],
                                port,
                                agent,
                                "attack" if i == 0 else "pass",
                                poll=0.04,
                                report=lambda _: None,
                            )
                        )
                    a, b = await asyncio.gather(*jobs)
                    self.assertEqual((a["result"], b["result"]), ("win", "loss"))
            finally:
                server.should_exit = True
                await task
        (path,) = output.glob("*.yrp")
        recording = read_replay(path)
        self.assertEqual(recording["names"][0], f"Agent {match.first + 1}")
        self.assertEqual(replay_to_win(cat, recording), match.first)

    async def test_wait_retry_opponent_chain_and_stop(self):
        def prompt(token):
            return {
                "status": "playing",
                "board": {"turn_player": "opponent"},
                "prompt": {
                    "decision": token,
                    "choices": [{"action": "pass", "index": 0}],
                },
            }

        call = AsyncMock(
            side_effect=[
                {"status": "building", "ready": True},
                {"status": "playing"},
                prompt("first"),
                {"locked": True},
                {"error": "not_available"},
                prompt("new"),
                {"status": "stopped"},
            ]
        )
        agent = AsyncMock()
        agent.ask.side_effect = ['{"indices":[0]}', '{"indices":[0]}']
        result = await drive(call, agent, "", poll=0, report=lambda _: None)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(agent.ask.await_count, 2)
        self.assertEqual(
            [c.args[0] for c in call.await_args_list],
            ["duel_state"] * 3 + ["my_deck", "play", "duel_state", "play"],
        )
        self.assertEqual(
            [c.kwargs["decision"] for c in call.await_args_list if c.args[0] == "play"],
            ["first", "new"],
        )

    async def test_bad_output_does_not_play(self):
        playing = {"status": "playing", "prompt": {"decision": "secret"}}
        call = AsyncMock(side_effect=[playing, {}] + [playing] * 5)
        agent = AsyncMock()
        agent.ask.return_value = '{"tool":"surrender"}'
        with self.assertRaises(AgentError):
            await drive(call, agent, "", report=lambda _: None)
        self.assertEqual(agent.ask.await_count, 5)
        self.assertEqual(
            {c.args[0] for c in call.await_args_list}, {"duel_state", "my_deck"}
        )
        for text in (
            '{"indices":[true]}',
            '{"indices":[1],"decision":"abc"}',
            '{"query":"","seat":0}',
        ):
            with self.assertRaises(ValueError):
                action(text, False)

    async def test_cli_resumes_exact_session(self):
        for host in ("codex", "claude"):
            agent = Agent(host, os.getcwd(), [sys.executable])

            def response(sid, host=host):
                text = '{"indices":[0]}'
                if host == "claude":
                    return json.dumps({"session_id": sid, "result": text})
                return "\n".join(
                    json.dumps(item)
                    for item in [
                        {"type": "thread.started", "thread_id": sid},
                        {
                            "type": "item.completed",
                            "item": {"type": "agent_message", "text": text},
                        },
                        {"type": "turn.completed"},
                    ]
                )

            session = str(uuid4())
            agent.invoke = AsyncMock(
                side_effect=[
                    response(session),
                    response(session),
                    response(str(uuid4())),
                ]
            )
            for _ in range(2):
                self.assertEqual(await agent.ask({}), '{"indices":[0]}')
            first, second = agent.invoke.await_args_list
            self.assertNotIn(session, first.args[0])
            self.assertIn(session, second.args[0])
            self.assertNotIn("--last", second.args[0])
            with self.assertRaises(AgentError):
                await agent.ask({})
