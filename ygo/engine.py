"""One trusted ocgcore instance per process. Never return engine packets to MCP."""

import ctypes as C
import re
import secrets
import struct

from .catalog import ROOT

# LP, opening hand, draw count, Master Rule 2020
DUEL_PARAMETERS = (8000, 5, 1, 5 << 16)
ZONES = {
    1: "deck",
    2: "hand",
    4: "monsters",
    8: "spells",
    16: "grave",
    32: "banished",
    64: "extra",
}
PHASES = {
    1: "draw",
    2: "standby",
    4: "main1",
    8: "battle_start",
    16: "battle_step",
    32: "damage",
    64: "damage_calculation",
    128: "battle",
    256: "main2",
    512: "end",
}
I, U, P = C.c_int32, C.c_uint32, C.c_void_p
CardReader = C.CFUNCTYPE(U, U, P)
ScriptReader = C.CFUNCTYPE(P, C.c_char_p, C.POINTER(I))
LogHandler = C.CFUNCTYPE(U, P, U)


def load_engine():
    dll = C.CDLL(str(ROOT / "build/ygo.dll"))
    for name, result, args in [
        ("set_card_reader", None, [CardReader]),
        ("set_script_reader", None, [ScriptReader]),
        ("set_message_handler", None, [LogHandler]),
        ("create_duel_v2", P, [P]),
        ("set_player_info", None, [P, I, I, I, I]),
        ("new_card", None, [P, U] + [C.c_uint8] * 5),
        ("start_duel", None, [P, U]),
        ("process", U, [P]),
        ("get_message", I, [P, P]),
        ("end_duel", None, [P]),
        ("table_info", None, [P, P]),
        ("visible_cards", I, [P, I, I, I, P, I]),
        ("query_field_count", I, [P, C.c_uint8, C.c_uint8]),
        ("set_responsei", None, [P, I]),
        ("set_responseb", None, [P, P]),
    ]:
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
    return dll


class VisibleEvents:
    def __init__(self, catalog):
        self.catalog = catalog
        self.events = [[], []]

    def record(self, packet):
        # Only complete, explicitly addressed confirmations and public activations.
        kind = packet[0]
        if kind in (54, 60, 62, 64) and len(packet) == 9:
            _, code, player, zone, slot, pos = struct.unpack("<BIBBBB", packet)
            if zone not in (4, 8) or player not in (0, 1):
                return
            name = {54: "set", 60: "summon", 62: "special_summon", 64: "flip_summon"}[
                kind
            ]
            for viewer in (0, 1):
                event = {
                    "event": name,
                    "side": "me" if viewer == player else "opponent",
                    "zone": ZONES[zone],
                    "slot": slot,
                }
                if kind != 54 and pos & 5:
                    event["card"] = self.catalog.label(code)
                self.note(viewer, event)
            return
        if kind == 110 and len(packet) == 9 and packet[2] == 4 and packet[6] in (0, 4):
            for viewer in (0, 1):
                self.note(
                    viewer,
                    {
                        "event": "attack",
                        "side": "me" if viewer == packet[1] else "opponent",
                        "attacker_slot": packet[3],
                        "target_slot": packet[7] if packet[6] else None,
                    },
                )
            return
        if kind == 70 and len(packet) == 17:
            code = struct.unpack_from("<I", packet, 1)[0]
            event = {
                "event": "activate",
                "card": self.catalog.label(code),
                "link": packet[-1],
            }
            recipients = [0, 1]
        elif kind in (30, 31, 42):
            start = 4 if kind == 31 else 3
            if len(packet) < start or len(packet) != start + 7 * packet[start - 1]:
                return
            cards = [
                self.catalog.label(code)
                for code, _, _, _ in struct.iter_unpack("<IBBB", packet[start:])
            ]
            if kind == 31:
                cards.sort(key=lambda item: item["id"])
            event = {
                "event": {30: "show_top", 31: "show_cards", 42: "show_extra"}[kind],
                "cards": cards,
            }
            recipients = [packet[1]] if kind == 31 else [0, 1]
        else:
            return
        for viewer in recipients:
            self.note(viewer, event)

    def note(self, viewer, event):
        self.events[viewer].append(event)
        self.events[viewer] = self.events[viewer][-24:]


class Engine(VisibleEvents):
    def __init__(self, catalog):
        super().__init__(catalog)
        self.lib = load_engine()
        self.handle = None
        self.failed = False
        self.cache = {}
        self.callbacks = (
            CardReader(self.read_card),
            ScriptReader(self.read_script),
            LogHandler(self.log),
        )
        self.lib.set_card_reader(self.callbacks[0])
        self.lib.set_script_reader(self.callbacks[1])
        self.lib.set_message_handler(self.callbacks[2])

    def log(self, handle, kind):
        if kind == 1:
            self.failed = True
        return 0

    def read_script(self, name, length):
        try:
            match = re.fullmatch(rb"(?:\./)?script/([A-Za-z0-9_-]+\.lua)", name)
            if not match:
                raise ValueError
            file = (self.catalog.scripts / match[1].decode("ascii")).resolve()
            if file.parent != self.catalog.scripts:
                raise ValueError
            if file not in self.cache:
                self.cache[file] = C.create_string_buffer(file.read_bytes())
            buf = self.cache[file]
            length[0] = len(buf) - 1
            return C.addressof(buf)
        except Exception:  # noqa: BLE001 - never unwind a ctypes callback into C++
            self.failed = True
            return None

    def read_card(self, code, dest):
        C.memset(dest, 0, 80)
        try:
            c = self.catalog.cards.get(code)
            if not c:
                return 0
            original = self.catalog.original(code)
            rule = self.catalog.canonical(code)
            level, link = c["level"], c["type"] & 0x4000000
            sets = [(c["setcode"] >> i) & 65535 for i in range(0, 64, 16)]
            sets = [s for s in sets if s]
            if code in (8512558, 55088578):  # YGOPro DataManager::extra_setcode
                sets = [0x8F, 0x54, 0x59, 0x82, 0x13A]
            data = struct.pack(
                "<II16H4I2i4I",
                code,
                original if original != code else 0,
                *sets,
                *([0] * (16 - len(sets))),
                c["type"],
                level & 255,
                c["attribute"],
                c["race"],
                c["atk"],
                0 if link else c["def"],
                (level >> 24) & 255,
                (level >> 16) & 255,
                c["def"] if link else 0,
                rule if rule != original else 0,
            )
            C.memmove(dest, data, len(data))
        except Exception:  # noqa: BLE001 - never unwind a ctypes callback into C++
            self.failed = True
        return 0

    def start(self, decks):
        if self.handle:
            raise RuntimeError
        seed = secrets.token_bytes(32)
        self.handle = self.lib.create_duel_v2(seed)
        if not self.handle or self.failed:
            raise RuntimeError("core initialization")
        piles = []
        lp, hand, draw, options = DUEL_PARAMETERS
        for player, (main, extra, _) in enumerate(decks):
            self.lib.set_player_info(self.handle, player, lp, hand, draw)
            for zone, cards in [(1, main), (64, extra)]:
                shuffled = list(cards)
                secrets.SystemRandom().shuffle(shuffled)
                piles.append(shuffled)
                for code in shuffled:
                    self.lib.new_card(self.handle, code, player, player, zone, 0, 8)
        if self.failed:
            raise RuntimeError("card initialization")
        self.lib.start_duel(self.handle, options)
        return seed, piles

    def close(self):
        if self.handle:
            self.lib.end_duel(self.handle)
            self.handle = None

    def advance(self, reply=None):
        if isinstance(reply, int):
            self.lib.set_responsei(self.handle, reply)
        elif isinstance(reply, bytes):
            if len(reply) > 256:
                raise ValueError
            self.lib.set_responseb(self.handle, reply.ljust(256, b"\0"))
        for _ in range(10000):
            result = self.lib.process(self.handle)
            size = result & 0x0FFFFFFF
            if self.failed or size > 2**20:
                raise RuntimeError("engine error")
            buf = C.create_string_buffer(size)
            if self.lib.get_message(self.handle, buf) != size:
                raise RuntimeError("packet size")
            if buf.raw[:1] == b"\x05" and size == 3:
                return buf.raw
            if size == 7 and buf.raw[0] == 2:
                # Addressed selection hints are meaningful only to this player.
                _, hint, recipient, value = struct.unpack("<BBBI", buf.raw)
                if hint == 3 and recipient in (0, 1) and value in self.catalog.messages:
                    self.note(
                        recipient,
                        {"event": "select_hint", "text": self.catalog.messages[value]},
                    )
                continue
            if size == 2 and buf.raw[0] == 132:
                return buf.raw
            if size and buf.raw[0] in (30, 31, 42, 54, 60, 62, 64, 70, 110):
                self.record(buf.raw)
                continue
            if result & 0x10000000 and size:
                return buf.raw
            if result & 0x20000000:
                break
        raise RuntimeError("engine stopped")

    def view(self, viewer):
        info = (I * 6)()
        self.lib.table_info(self.handle, info)
        board = {
            "recent": list(self.events[viewer]),
            "turn": info[0],
            "turn_player": "me" if viewer == info[1] else "opponent",
            "phase": PHASES.get(info[2], "transition"),
            "chain_length": info[5],
        }
        for player, key in [(viewer, "me"), (1 - viewer, "opponent")]:
            side = board[key] = {"lp": info[3 + player]}
            for zone, name in ZONES.items():
                if zone in (1, 2, 64):
                    side[name + "_count"] = self.lib.query_field_count(
                        self.handle, player, zone
                    )
                if zone == 1 or (zone == 2 and viewer != player):
                    continue
                rows = (I * (256 * 5))()
                count = self.lib.visible_cards(
                    self.handle, viewer, player, zone, rows, 256
                )
                if count < 0:
                    raise RuntimeError
                cards = side[name] = []
                for i in range(count):
                    slot, code, pos, atk, defense = rows[5 * i : 5 * i + 5]
                    entry = self.catalog.label(code) if code else {"hidden": True}
                    if slot >= 0:
                        entry["slot"] = slot
                    if zone in (4, 8, 32, 64):
                        entry["face_up"] = bool(pos & 5)
                    if zone == 4:
                        entry["stance"] = "attack" if pos & 3 else "defense"
                        if pos & 5:
                            entry.update(atk=atk, defense=defense)
                    cards.append(entry)
                if zone == 64:
                    cards.sort(key=lambda c: c["id"])
        if self.failed:
            raise RuntimeError
        return board
