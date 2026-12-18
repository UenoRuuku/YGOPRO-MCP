"""Local configuration and immutable, public card catalogue."""

import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "resources.json"
EXTRA = 0x40 | 0x2000 | 0x800000 | 0x4000000
TOKEN = 0x4000


def paths():
    if CONFIG.exists():
        return tuple(Path(p) for p in json.loads(CONFIG.read_text(encoding="utf-8")))
    base = Path(os.environ["APPDATA"]) / "MyCardLibrary/ygopro"
    return base, base / "script", base / "pics"


def choose():
    from tkinter import Tk, filedialog

    ui = Tk()
    ui.withdraw()
    base, scripts, pics = paths()
    chosen = []
    for i, (title, default) in enumerate(
        zip(
            ("原版 YGOPro（含 cards.cdb 和 lflist.conf）", "Lua 脚本目录", "卡图目录"),
            (base, scripts, pics),
        )
    ):
        if i and chosen[0] != base:
            default = chosen[0] / ("script" if i == 1 else "pics")
        value = filedialog.askdirectory(title=title, initialdir=default, mustexist=True)
        if not value:
            return
        chosen.append(Path(value).resolve())
    Catalog(*chosen)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(list(map(str, chosen)), ensure_ascii=False), encoding="utf-8"
    )
    tmp.replace(CONFIG)


class Catalog:
    def __init__(self, root, scripts, pics):
        self.scripts, self.pics = scripts.resolve(), pics.resolve()
        if not self.pics.is_dir() or not all(
            (scripts / f"{s}.lua").is_file()
            for s in ("constant", "procedure", "utility")
        ):
            raise ValueError("Check scripts and picture directory")
        self.cards = {}
        uri = (root / "cards.cdb").resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute(
                "SELECT d.*, t.* FROM datas d JOIN texts t ON d.id=t.id"
            ):
                self.cards[row["id"]] = dict(row)
        self.messages = {}
        strings = root / "strings.conf"
        if strings.is_file():
            for line in strings.read_text(encoding="utf-8-sig").splitlines():
                parts = line.split(maxsplit=2)
                if len(parts) == 3 and parts[0] == "!system" and parts[1].isdigit():
                    self.messages[int(parts[1])] = parts[2]
        self.limits = {}
        self.format = None
        for line in (root / "lflist.conf").read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("!"):
                if self.format:
                    break
                self.format = line[1:].strip()
            elif self.format and line[:1].isdigit():
                code, limit, *_ = line.split()
                self.limits[int(code)] = int(limit)
        if not self.format or not self.limits:
            raise ValueError("No banlist")

    def original(self, code):
        alias = self.cards[code]["alias"]
        return alias if alias and code != 5405695 and abs(code - alias) < 20 else code

    def canonical(self, code):
        original = self.original(code)
        return self.cards.get(original, {}).get("alias") or original

    def limit(self, code):
        return min(
            self.limits.get(i, 3)
            for i in (code, self.original(code), self.canonical(code))
        )

    def label(self, code):
        return {"id": code, "name": self.cards.get(code, {}).get("name", "")}

    def describe(self, code):
        c = self.cards[code]
        return dict(
            self.label(code),
            text=c["desc"],
            type=c["type"],
            atk=c["atk"],
            defense=None if c["type"] & 0x4000000 else c["def"],
            level=c["level"] & 255,
            race=c["race"],
            attribute=c["attribute"],
            limit=self.limit(code),
            pile="extra" if c["type"] & EXTRA else "main",
        )

    def search(self, query, offset):
        q = query.strip().casefold()
        matches = [
            i
            for i, c in self.cards.items()
            if str(i) == q
            or q in (c["name"] or "").casefold()
            or q in (c["desc"] or "").casefold()
        ]
        matches.sort(
            key=lambda i: (
                str(i) != q,
                q not in (self.cards[i]["name"] or "").casefold(),
                i,
            )
        )
        return {
            "format": self.format,
            "total": len(matches),
            "cards": [self.describe(i) for i in matches[offset : offset + 12]],
        }

    def validate(self, main, extra, side):
        errors = []
        if not (40 <= len(main) <= 60 and len(extra) <= 15 and len(side) <= 15):
            errors.append("main 40-60, extra 0-15, side 0-15")
        counts = Counter()
        for pile, codes in [("main", main), ("extra", extra), ("side", side)]:
            for code in codes:
                c = self.cards.get(code)
                if not c or c["type"] & TOKEN or not c["ot"] & 1:
                    errors.append(f"{code}: unavailable in OCG")
                    continue
                if pile != "side" and bool(c["type"] & EXTRA) != (pile == "extra"):
                    errors.append(f"{code}: wrong pile")
                key = self.canonical(code)
                counts[key] += 1
                if counts[key] > self.limit(code):
                    errors.append(f"{key}: copy limit")
                if (not c["type"] & 0x10 or c["type"] & 0x1000000) and not (
                    self.scripts / f"c{self.original(code)}.lua"
                ).is_file():
                    errors.append(f"{code}: script unavailable")
        return list(dict.fromkeys(errors))

    def picture(self, code):
        if code in self.cards:
            for suffix in (".jpg", ".png"):
                file = (self.pics / f"{code}{suffix}").resolve()
                if (
                    file.parent == self.pics
                    and file.is_file()
                    and file.stat().st_size <= 4_000_000
                ):
                    return file.read_bytes(), suffix[1:]
        return None


if __name__ == "__main__":
    choose()
