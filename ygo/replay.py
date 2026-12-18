"""Local, referee-only YGOPro YRP2 recording (gframe/replay.h and single_duel.cpp)."""

import logging
import lzma
import secrets
import struct
import tempfile
import time
from pathlib import Path

# The pinned client accepts YRP2 with REPLAY_UNIFORM and an 80-byte header.
HEADER = struct.Struct("<4s5IBI2xB32sB15x")
VERSION = 0x1362
UNIFORM = 0x10
COMPRESSED = 0x01
OTHER_SHUFFLE = 4  # Initial deck order was randomized outside ocgcore.
MAX_BODY = 0x80000
MAX_COMPRESSED = 65534 - HEADER.size
DICT_SIZE = 1 << 24
logger = logging.getLogger(__name__)


class Replay:
    def __init__(self, first, seed, piles, parameters):
        self.started = int(time.time())
        self.first = first
        self.seed = seed
        self.body = bytearray()
        for seat in (first, 1 - first):
            name = f"Agent {seat + 1}".encode("utf-16-le")
            self.body.extend(name.ljust(40, b"\0"))
        self.body.extend(struct.pack("<4I", *parameters))
        for cards in piles:
            self.body.extend(struct.pack(f"<{1 + len(cards)}I", len(cards), *cards))

    def append(self, response):
        if isinstance(response, int):
            response = struct.pack("<I", response & 0xFFFFFFFF)
        if (
            not 1 <= len(response) <= 255
            or len(self.body) + 1 + len(response) > MAX_BODY
        ):
            raise ValueError("Response or replay exceeds YRP limits")
        self.body.append(len(response))
        self.body.extend(response)

    def encode(self):
        # The client's LZMA1EXT decoder also accepts the LZMA1 end marker.
        payload = lzma.compress(
            self.body,
            format=lzma.FORMAT_RAW,
            filters=[
                {
                    "id": lzma.FILTER_LZMA1,
                    "dict_size": DICT_SIZE,
                    "lc": 3,
                    "lp": 0,
                    "pb": 2,
                    "nice_len": 32,
                    "mf": lzma.MF_BT4,
                }
            ],
        )
        flags = UNIFORM | COMPRESSED
        if len(payload) > MAX_COMPRESSED:
            flags = UNIFORM
            payload = self.body
        header = HEADER.pack(
            b"yrp2",
            VERSION,
            flags,
            0,
            len(self.body),
            self.started,
            0x5D,
            DICT_SIZE,
            OTHER_SHUFFLE,
            self.seed,
            1,
        )
        return header + payload

    def save(self, directories, winner, surrendered):
        result = "draw" if winner is None else f"P{winner + 1}-win"
        if surrendered:
            result += "-surrender"
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.started))
        name = (
            f"MCP-{stamp}-P{self.first + 1}-first-{result}-{secrets.token_hex(5)}.yrp"
        )
        data = self.encode()
        for directory in directories:
            try:
                path = directory / name
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                temp = None
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=directory, delete=False, suffix=".tmp"
                    ) as f:
                        temp = Path(f.name)
                        f.write(data)
                    temp.replace(path)
                finally:
                    if temp is not None:
                        temp.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Replay directory unavailable: %s (%s)", directory, exc)
                continue
            print(f"Replay saved: {path}", flush=True)
            return
        logger.error("No replay saved. Check the referee's output directory.")
