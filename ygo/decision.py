"""Translate only documented decision packets into single-use player choices."""

import secrets
import struct

from .engine import ZONES


class Reader:
    def __init__(self, packet):
        self.packet, self.offset = packet, 0

    def take(self, fmt):
        values = struct.unpack_from("<" + fmt, self.packet, self.offset)
        self.offset += struct.calcsize("<" + fmt)
        return values

    def byte(self):
        return self.take("B")[0]

    def word(self):
        return self.take("I")[0]


class Choices:
    def public(self):
        return dict(
            self.details,
            decision=self.id,
            choices=[dict(item, index=i) for i, (item, _) in enumerate(self.entries)],
        )


class Decision(Choices):
    def __init__(self, packet, board, catalog):
        r = Reader(packet)
        kind = r.byte()
        mode = r.byte() if kind == 23 else None
        self.player = player = r.byte()
        if player not in (0, 1):
            raise ValueError
        self.id = secrets.token_urlsafe(16)
        self.entries = []
        self.encoding = "single"
        self.details = {"min": 1, "max": 1}
        self.cancel = None

        def add(action, response, **fields):
            self.entries.append(({"action": action, **fields}, response))

        def card():
            code, owner, zone, slot = r.take("IBBB")
            code &= 0x7FFFFFFF
            side = "me" if owner == player else "opponent"
            name = ZONES.get(zone, "other")
            data = {"side": side, "zone": name}
            if zone in (4, 8, 16, 32) or (zone == 2 and owner == player):
                data["slot"] = slot
            # Never trust the packet's code for an opponent object. Resolve only
            # through the already filtered board. Never publish deck sequences.
            if owner == player and zone in ZONES:
                if code:
                    data.update(catalog.label(code))
            elif "slot" in data and owner == 1 - player:
                for entry in board[side][name]:
                    if entry.get("slot") == slot and entry.get("id") == code:
                        data.update(catalog.label(code))
            return data

        def effect(item):
            desc = r.word()
            if desc and item.get("id") == desc >> 4:
                item["effect"] = catalog.cards.get(desc >> 4, {}).get(
                    f"str{(desc & 15) + 1}"
                ) or str(desc & 15)
            elif 0 < desc < 10000:
                item["system_prompt"] = catalog.messages.get(desc, desc)

        if kind in (10, 11):
            groups = (
                ["activate", "attack"]
                if kind == 10
                else [
                    "summon",
                    "special_summon",
                    "change_position",
                    "set_monster",
                    "set_spell_trap",
                    "activate",
                ]
            )
            for op, name in enumerate(groups):
                for i in range(r.byte()):
                    item = card()
                    if name == "activate":
                        effect(item)
                    if name == "attack":
                        item["direct_possible"] = bool(r.byte())
                    add(name, (i << 16) | op, **item)
            phases = (
                ["main2", "end_turn"]
                if kind == 10
                else ["battle", "end_turn", "shuffle_hand"]
            )
            for i, name in enumerate(phases, len(groups)):
                if r.byte():
                    add(name, i)
        elif kind == 16:
            n, _, _, _ = r.take("BBII")
            forced = False
            for i in range(n):
                _, required = r.take("BB")
                item = card()
                r.byte()
                effect(item)
                forced |= bool(required)
                add("chain", i, required=bool(required), **item)
            if not forced:
                add("pass", -1)
        elif kind in (12, 13):
            item = {}
            if kind == 12:
                item = card()
                r.byte()
            effect(item)
            add("yes", 1, **item)
            add("no", 0, **item)
        elif kind in (14, 143):
            for i in range(r.byte()):
                if kind == 143:
                    add("number", i, number=r.word())
                else:
                    option = {"option": i}
                    effect(option)
                    add("choose", i, **option)
        elif kind in (15, 20, 26):
            finish = kind == 26 and r.byte()
            cancel, low, high = r.take("BBB")
            self.encoding = "indices"
            if kind != 26:
                self.details.update(min=low if kind == 15 else 1, max=high)
            if kind == 20:
                self.details["tribute_required"] = low
            for group in range(2 if kind == 26 else 1):
                for _ in range(r.byte()):
                    item, value = card(), r.byte()
                    if kind == 20:
                        item["tribute"] = value
                    add("unselect" if group else "select", len(self.entries), **item)
            if cancel or finish:
                self.cancel = -1
                add("finish" if finish else "cancel", None)
        elif kind in (18, 24):
            count, mask = r.take("BI")
            self.encoding = "places"
            self.details.update(min=count or 1, max=count or 1)
            for bit in range(32):
                zone, slot = (8 if bit & 8 else 4), bit % 8
                if mask & (1 << bit) or (zone == 4 and slot == 7):
                    continue
                side = player ^ (bit // 16)
                add(
                    "place" if kind == 18 else "disable",
                    bytes((side, zone, slot)),
                    side="me" if side == player else "opponent",
                    zone=ZONES[zone],
                    slot=slot,
                )
            if not count:
                add("cancel", bytes((player, 0, 0)))
        elif kind == 19:
            _, mask = r.take("IB")
            for bit, name in enumerate(
                ("attack", "set_attack", "defense", "set_defense")
            ):
                if mask & (1 << bit):
                    add(name, 1 << bit)
        elif kind == 22:
            counter, total, n = r.take("HHB")
            if not 0 < n <= 128:
                raise ValueError
            self.encoding = "counters"
            self.details.update(
                counter_type=counter,
                required=total,
                input="one amount per choice",
                min=n,
                max=n,
            )
            for i in range(n):
                item = card()
                capacity = r.take("H")[0]
                add("remove_counters", i, available=capacity, **item)
        elif kind == 142:
            for _ in range(r.byte()):
                r.word()  # The engine retains the actual declaration filter.
            self.encoding = "announce"
            self.catalog = catalog
            self.details.update(input="one public printed card ID")
            add("announce_card", None)
        elif kind == 23:
            target, low, high = r.take("IBB")
            self.encoding = "indices"
            self.details.update(
                sum_target=target,
                comparison="at_least" if mode else "exact",
                mandatory=[],
            )
            for group in (0, 1):
                for i in range(r.byte()):
                    item, value = card(), r.word()
                    item["values"] = [value & 65535] + (
                        [value >> 16] if value >> 16 else []
                    )
                    if group:
                        add("material", i, **item)
                    else:
                        self.details["mandatory"].append(item)
            self.details.update(min=low, max=high or len(self.entries))
        elif kind == 25:
            self.encoding = "sort"
            n = r.byte()
            self.details.update(min=n, max=n)
            for i in range(n):
                add("order", i, **card())
            self.cancel = b"\xff"
            add("cancel", None)
        elif kind in (140, 141):
            count, mask = r.take("BI")
            self.encoding = "bits"
            self.details.update(min=count, max=count)
            for bit in range(32):
                if mask & (1 << bit):
                    add(
                        "race" if kind == 140 else "attribute", 1 << bit, value=1 << bit
                    )
        elif kind == 132:
            for i, name in enumerate(("scissors", "rock", "paper"), 1):
                add(name, i)
        else:
            raise ValueError("unsupported prompt")
        if r.offset != len(packet) or not self.entries:
            raise ValueError("unrecognized packet")
        # The option order and opaque tokens must not encode original deck order.
        self.entries.sort(
            key=lambda pair: (pair[0].get("zone") == "deck", pair[0].get("id", 0))
        )

    def encode(self, indices):
        if self.encoding == "announce":
            if (
                len(indices) != 1
                or type(indices[0]) is not int
                or indices[0] not in self.catalog.cards
            ):
                raise ValueError
            return indices[0]
        if self.encoding == "counters":
            if (
                len(indices) != len(self.entries)
                or sum(indices) != self.details["required"]
            ):
                raise ValueError
            amounts = [0] * len(indices)
            for amount, (item, original) in zip(indices, self.entries):
                if type(amount) is not int or not 0 <= amount <= item["available"]:
                    raise ValueError
                amounts[original] = amount
            return struct.pack(f"<{len(amounts)}H", *amounts)
        if len(set(indices)) != len(indices) or any(
            type(i) is not int or i < 0 or i >= len(self.entries) for i in indices
        ):
            raise ValueError
        values = [self.entries[i][1] for i in indices]
        if values == [None] and self.cancel is not None:
            return self.cancel
        if (
            None in values
            or not self.details["min"] <= len(values) <= self.details["max"]
        ):
            raise ValueError
        if self.encoding == "indices":
            if (
                "tribute_required" in self.details
                and sum(self.entries[i][0]["tribute"] for i in indices)
                < self.details["tribute_required"]
            ):
                raise ValueError
            mandatory = len(self.details.get("mandatory", []))
            return bytes([len(values) + mandatory] + [0] * mandatory + values)
        if self.encoding == "places":
            payload = b"".join(values)
            if len(payload) > 256:
                raise ValueError
            return payload
        if self.encoding == "sort":
            return bytes(values.index(i) for i in range(len(values)))
        if self.encoding == "bits":
            return sum(values)
        return values[0]
