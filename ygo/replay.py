"""Trusted local recording and end-of-match YGOPro YRP2 storage (gframe/replay.h and single_duel.cpp)."""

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


def _network_body(packet):
    if not HEADER.size < len(packet) <= 65534:
        return None
    magic, version, flags, _, size, _, prop, dictionary, shuffle, _, header = (
        HEADER.unpack_from(packet)
    )
    # Older YRP2 writers leave header_version and/or shuffle metadata zero.
    if (
        magic != b"yrp2"
        or version != VERSION
        or header not in (0, 1)
        or flags not in (UNIFORM, UNIFORM | COMPRESSED)
        or shuffle > OTHER_SHUFFLE
    ):
        return None
    payload = packet[HEADER.size :]
    if not flags & COMPRESSED:
        return payload if size in (0, len(payload)) else None
    if not 112 <= size <= MAX_BODY or prop != 93 or not 0 < dictionary <= DICT_SIZE:
        return None
    # gframe uses LZMA1EXT with an optional end marker. Supply the declared
    # size for markerless streams and the LZMA-alone sentinel for marked ones.
    # Raw decoding past the declared end can interpret padding as another byte.
    for length in (struct.pack("<Q", size), b"\xff" * 8):
        decoder = lzma.LZMADecompressor(
            format=lzma.FORMAT_ALONE, memlimit=2 * DICT_SIZE
        )
        try:
            body = decoder.decompress(
                packet[24:29] + length + payload, max_length=size + 1
            )
        except lzma.LZMAError:
            continue
        if len(body) == size and decoder.eof and not decoder.unused_data:
            return body
    return None


class NetworkReplays:
    """Keep server recordings outside both MCP roles until STOC_DUEL_END."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.packets = []

    def collect(self, game, packet):
        if not 1 <= game <= 3 or len(self.packets) >= game:
            return
        if any(data == packet for _, data in self.packets):
            return
        body = _network_body(packet)
        if body is None:
            return
        # Replay::ReadInfo reads two names, duel parameters and four piles.
        offset = 96
        for _ in range(4):
            if offset + 4 > len(body):
                return
            (count,) = struct.unpack_from("<I", body, offset)
            offset += 4 + 4 * count
            if count > 250 or offset > len(body):
                return
        self.packets.append((game, packet))

    def save(self, count):
        if len(self.packets) != count:
            logger.warning(
                "Server provided %d valid replays for %d games",
                len(self.packets),
                count,
            )
        if not self.packets:
            return
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = self.directory / (
                time.strftime("Online-%Y%m%d-%H%M%S-") + secrets.token_hex(4)
            )
            folder.mkdir(mode=0o700)
            # A server may send each replay immediately or send the entire
            # Match in order at the end. Each arrival bounds its game number.
            number = count + 1
            for game, data in reversed(self.packets):
                number = min(game, number - 1)
                target = folder / f"Game-{number}.yrp"
                with target.open("xb") as out:
                    out.write(data)
                print(f"Replay saved: {target}", flush=True)
        except OSError as exc:
            logger.warning("Unable to save server replays: %s", exc)
