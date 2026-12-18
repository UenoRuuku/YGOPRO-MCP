"""Reconstruct one player's board from gframe single_duel.cpp messages."""

import struct

from .catalog import EXTRA
from .engine import PHASES, ZONES, VisibleEvents

FIELD = (4, 8)


class Board(VisibleEvents):
    def __init__(self, catalog, start):
        super().__init__(catalog)
        _, self.me, _, a, b, d0, e0, d1, e1 = struct.unpack("<BBBii4H", start)
        if self.me not in (0, 1) or max(d0, d1, e0, e1) > 255:
            raise ValueError("not a duelist")
        self.lp = [a, b]
        self.turn = self.turn_player = self.chain = 0
        self.phase = "transition"
        self.solving = False
        self.pending_stats = set()
        # A deck is just a count. Never store its order, even for our own cards.
        self.decks = [d0, d1]
        self.zones = [
            {
                2: [],
                4: [None] * 7,
                8: [None] * 8,
                16: [],
                32: [],
                64: [{"hidden": True, "face_up": False} for _ in range(n)],
            }
            for n in (e0, e1)
        ]

    def view(self):
        board = {
            "turn": self.turn,
            "turn_player": "me" if self.turn_player == self.me else "opponent",
            "phase": self.phase,
            "chain_length": self.chain,
            "recent": list(self.events[self.me]),
        }
        if self.solving or self.pending_stats:
            board["stats_pending_refresh"] = True
        for player, name in ((self.me, "me"), (1 - self.me, "opponent")):
            zones = self.zones[player]
            side = board[name] = {
                "lp": self.lp[player],
                "deck_count": self.decks[player],
                "hand_count": len(zones[2]),
                "extra_count": len(zones[64]),
            }
            for zone, pile in zones.items():
                if zone == 2 and player != self.me:
                    continue
                cards = side[ZONES[zone]] = []
                for i, card in enumerate(pile):
                    if card is None:
                        continue
                    if zone == 64:
                        if "id" in card and (player == self.me or card["face_up"]):
                            cards.append(card.copy())
                    else:
                        cards.append(dict(card, slot=i))
                if zone == 64:
                    cards.sort(key=lambda c: c["id"])
        return board

    def card(self, player, zone, code, pos):
        face_up = bool(pos & 5)
        visible = player == self.me or zone == 16 or (zone != 2 and face_up)
        code &= 0x7FFFFFFF
        result = self.catalog.label(code) if visible and code else {"hidden": True}
        if zone in (4, 8, 32, 64):
            result["face_up"] = face_up
        if zone == 4:
            result["stance"] = "attack" if pos & 3 else "defense"
        return result

    def query(self, player, zone, data, slot=None):
        # query_field_card: variable length rows, with cached attributes omitted.
        # A 4-byte row means empty, a zeroed payload means occupied but hidden.
        if zone == 1:
            return
        pile = self.zones[player][zone]
        rows = []
        offset = 0
        while offset < len(data):
            (size,) = struct.unpack_from("<I", data, offset)
            if size < 4 or size % 4 or offset + size > len(data) or len(rows) >= 256:
                raise ValueError("invalid card row")
            row = data[offset : offset + size]
            offset += size
            if size == 4:
                rows.append(None)
                continue
            (flags,) = struct.unpack_from("<I", row, 4)
            idx = len(rows) if slot is None else slot
            old = pile[idx] if idx < len(pile) else None
            if not flags:
                pos = 2 if old and old.get("stance") == "attack" else 8
                rows.append(self.card(player, zone, 0, pos))
                continue
            if flags == 1 and slot is not None:
                # MyCard masks single-card updates with QUERY_CODE and padding.
                # Never infer visibility or occupancy from a code alone.
                (code,) = struct.unpack_from("<I", row, 8)
                code &= 0x7FFFFFFF
                if player == self.me and old and code and code != old.get("id"):
                    card = self.catalog.label(code)
                    for key in ("face_up", "stance"):
                        if key in old:
                            card[key] = old[key]
                    rows.append(card)
                else:
                    rows.append(old)
                continue
            if flags & 3 != 3:
                raise ValueError("missing card or position")
            code, location = struct.unpack_from("<II", row, 8)
            card = self.card(player, zone, code, location >> 24)
            if zone == 4 and card["face_up"] and "id" in card:
                for flag, key in ((256, "atk"), (512, "defense")):
                    if flags & flag:
                        start = 8 + 4 * (flags & (flag - 1)).bit_count()
                        (card[key],) = struct.unpack_from("<i", row, start)
                    elif old and old.get("id") == code and key in old:
                        card[key] = old[key]
            rows.append(card)
        if slot is None:
            if zone in FIELD and len(rows) != len(pile):
                raise ValueError("invalid field size")
            pile[:] = rows
        elif len(rows) == 1:
            pile[slot] = rows[0]
        elif rows:
            raise ValueError("invalid card update")

    def move(self, packet):
        _, code, src, old, index, _, dst, zone, slot, pos, _ = struct.unpack(
            "<BI8BI", packet
        )
        if old == 1:
            self.decks[src] -= 1
        elif old in FIELD:
            self.zones[src][old][index] = None
        elif old and not old & 128:  # overlay materials do not occupy a field slot
            self.zones[src][old].pop(index)
        if zone == 1:
            self.decks[dst] += 1
        elif zone and not zone & 128:
            card = self.card(dst, zone, code, pos)
            pile = self.zones[dst][zone]
            if zone in FIELD:
                pile[slot] = card
            else:
                if len(pile) >= 256:
                    raise ValueError("zone overflow")
                pile.insert(slot, card)

    def update(self, packet):
        kind = packet[0]
        # A summon can change continuous effects on either field. A single
        # card update does not refresh the other monsters in this window.
        if kind in (50, 53, 55, 60, 62, 64, 73, 74):
            self.pending_stats.update((0, 1))
        if kind == 6:
            self.query(packet[1], packet[2], packet[3:])
            if packet[2] == 4:
                self.pending_stats.discard(packet[1])
        elif kind == 7:
            self.query(packet[1], packet[2], packet[4:], packet[3])
        elif kind in (33, 39, 90):  # shuffled hand, shuffled extra, draw
            player, count = packet[1:3]
            zone = 64 if kind == 39 else 2
            pile = self.zones[player][zone]
            cards = [
                self.card(player, zone, code, 8)
                for code in struct.unpack(f"<{count}I", packet[3:])
            ]
            if kind == 90:
                if count > self.decks[player] or len(pile) + count > 256:
                    raise ValueError("invalid draw")
                self.decks[player] -= count
                pile.extend(cards)
            elif kind == 33:
                pile[:] = cards
            else:
                # The packet counts the entire Extra Deck. Face-up Pendulums
                # remain at the end, even when the opponent receives zero IDs.
                public = [c for c in pile if c and c.get("face_up")]
                if len(public) > count:
                    raise ValueError("invalid extra count")
                pile[:] = cards[: count - len(public)] + public
        elif kind == 35:
            player = packet[1]
            zones = self.zones[player]
            grave = zones[16]
            self.decks[player] = len(grave)
            for card in grave:
                code = card["id"]
                if self.catalog.cards.get(code, {}).get("type", 0) & EXTRA:
                    self.decks[player] -= 1
                    zones[64].insert(0, self.card(player, 64, code, 8))
            grave.clear()  # followed by RefreshGrave
        elif kind == 36:
            # Invalidate shuffled sets until the authoritative field refresh.
            zone, count = packet[1:3]
            for player, _, slot, _ in struct.iter_unpack(
                "<4B", packet[3 : 3 + count * 4]
            ):
                self.zones[player][zone][slot] = self.card(player, zone, 0, 8)
        elif kind == 40:
            self.turn += 1
            self.turn_player = packet[1]
            self.phase = "transition"
        elif kind == 41:
            self.phase = PHASES.get(struct.unpack("<H", packet[1:])[0], "transition")
        elif kind == 50:
            self.move(packet)
        elif kind == 53:
            code, player, zone, slot, _, pos = struct.unpack("<I5B", packet[1:])
            self.zones[player][zone][slot] = self.card(player, zone, code, pos)
        elif kind == 55:
            a, b = struct.iter_unpack("<I4B", packet[1:])
            for (_, player, zone, slot, _), (code, _, _, _, pos) in ((a, b), (b, a)):
                self.zones[player][zone][slot] = self.card(player, zone, code, pos)
        elif kind in (91, 92, 94, 100):
            player, amount = struct.unpack("<Bi", packet[1:])
            if kind == 94:
                self.lp[player] = amount
            else:
                self.lp[player] = max(
                    0, self.lp[player] + (amount if kind == 92 else -amount)
                )
        elif kind == 111:
            # Battle stats can be newer than the last cached field query.
            for player, zone, slot, atk, defense in struct.iter_unpack(
                "<3Bxiix", packet[1:]
            ):
                if zone == 4:
                    card = self.zones[player][zone][slot]
                    if card and card.get("face_up") and "id" in card:
                        card.update(atk=atk, defense=defense)
        elif kind == 2:
            hint, recipient, value = struct.unpack("<BBI", packet[1:])
            if hint == 3 and recipient == self.me and value in self.catalog.messages:
                self.note(
                    self.me,
                    {"event": "select_hint", "text": self.catalog.messages[value]},
                )
        else:
            if kind == 70:
                self.chain = packet[-1]
            elif kind == 72:
                # A choice during resolution can precede the server's next
                # RefreshMzone. Only the last published stats are available.
                self.solving = True
            elif kind in (73, 74):
                self.solving = False
                if kind == 74:
                    self.chain = 0
            self.record(packet)
