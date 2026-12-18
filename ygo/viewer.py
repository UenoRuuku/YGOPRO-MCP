"""Read-only local viewer. No engine, MCP player or resource configuration access."""

from tkinter import Label, Tk, simpledialog
from tkinter.scrolledtext import ScrolledText

import httpx

PHASES = {
    "draw": "抽卡",
    "standby": "准备",
    "main1": "主要阶段 1",
    "main2": "主要阶段 2",
    "battle_start": "战斗开始",
    "battle_step": "战斗步骤",
    "battle": "战斗",
    "damage": "伤害步骤",
    "damage_calculation": "伤害计算",
    "end": "结束阶段",
}
ACTIONS = {
    "scissors": "剪刀",
    "rock": "石头",
    "paper": "布",
    "go_first": "选择先攻",
    "go_second": "选择后攻",
    "summon": "通常召唤",
    "special_summon": "特殊召唤",
    "change_position": "改变表示形式",
    "set_monster": "盖放怪兽",
    "set_spell_trap": "盖放魔法或陷阱",
    "activate": "发动",
    "chain": "连锁",
    "pass": "放弃连锁",
    "select": "选择",
    "unselect": "取消选择",
    "place": "放置",
    "attack": "攻击",
    "battle": "进入战斗阶段",
    "main2": "进入主要阶段 2",
    "end_turn": "结束回合",
    "finish": "完成",
    "cancel": "取消",
    "yes": "确认",
    "no": "否",
    "defense": "守备表示",
    "set_defense": "里侧守备表示",
    "shuffle_hand": "洗切手牌",
    "material": "选择素材",
    "order": "排序",
    "choose": "选择效果",
    "disable": "封锁区域",
    "announce_card": "宣言卡名",
    "remove_counters": "移除指示物",
}
ZONES = {
    "monsters": "怪兽区",
    "spells": "魔陷区",
    "hand": "手牌",
    "extra": "额外",
    "deck": "卡组",
    "grave": "墓地",
    "banished": "除外",
}


def card_text(card):
    slot = f"{card['slot'] + 1} · " if "slot" in card else ""
    name = card.get("name") or (
        "盖卡" if card.get("hidden") else str(card.get("id", ""))
    )
    if card.get("face_up") is False and not card.get("hidden"):
        name += "（里侧）"
    if "stance" in card:
        name += "  攻" if card["stance"] == "attack" else "  守"
    if "atk" in card and "defense" in card:
        name += f"  {card['atk']}/{card['defense']}"
    return slot + name


def describe(view):
    board = view.get("board")
    if board:
        player = "我方" if board["turn_player"] == "me" else "对方"
        title = f"第 {board['turn']} 回合    {player}    {PHASES.get(board['phase'], '阶段转换')}    连锁 {board['chain_length']}"
        if board.get("stats_pending_refresh"):
            title += "    攻防待刷新"
    elif view["status"] == "finished":
        title = {"win": "我方获胜", "loss": "我方落败", "draw": "平局"}[view["result"]]
    elif view["status"] == "game_over":
        title = "本局结束，等待服务器结算"
    elif view["status"] == "siding":
        title = "等待对方换备" if view["ready"] else "我方 Agent 正在换备"
    elif view["status"] == "connecting":
        title = "正在连接对战房间"
    elif view["status"] == "opening":
        title = "猜拳与先后攻选择"
    elif view["status"] == "building":
        title = "等待对手或房主开始" if view["ready"] else "等待我方 Agent 完成组卡"
    else:
        title = "对局已中止"
    if "match" in view:
        score = view["match"]
        title = f"第 {score['game']} 局 · {score['wins']} 胜 {score['losses']} 负 {score['draws']} 平    {title}"
    lines = []
    if board:
        for key, label in [("opponent", "对方"), ("me", "我方 Agent")]:
            side = board[key]
            lines.append(
                f"{label}    LP {side['lp']}     手牌 {side['hand_count']}     卡组 {side['deck_count']}     额外 {side['extra_count']}"
            )
            for zone, caption in ZONES.items():
                if zone not in side:
                    continue
                names = "    /    ".join(map(card_text, side[zone]))
                if names or zone in ("monsters", "spells"):
                    lines.append(f"  {caption}     {names or '—'}")
            lines.append("")
    lines.append("我方已执行的操作  ·  最新在前")
    for group in reversed(view["actions"]):
        text = []
        for item in group["moves"]:
            name = ACTIONS.get(item["action"], item["action"])
            zone = ZONES.get(item.get("zone"), "")
            if item.get("side") == "opponent":
                zone = "对方" + zone
            if "slot" in item:
                zone += str(item["slot"] + 1)
            text.append(" ".join(filter(None, [name, item.get("name"), zone])))
        lines.append(f"  T{group['turn']:02}     " + ("、".join(text) or "确认空选"))
    return title, "\n".join(lines)


def main():
    root = Tk()
    root.withdraw()
    token = simpledialog.askstring(
        "YGO · 只读观战", "请输入本方 Viewer 观战口令", show="*", parent=root
    )
    if not token:
        return
    root.title("YGO · 只读观战")
    root.geometry("930x670")
    root.minsize(600, 400)
    status = Label(
        root,
        anchor="w",
        padx=20,
        pady=16,
        font=("Microsoft YaHei UI", 14, "bold"),
        bg="#113d42",
        fg="white",
    )
    status.pack(fill="x")
    panel = ScrolledText(
        root,
        wrap="word",
        padx=20,
        pady=15,
        spacing3=6,
        font=("Microsoft YaHei UI", 11),
        bg="#f5f7f6",
        fg="#183137",
        relief="flat",
        state="disabled",
    )
    panel.pack(fill="both", expand=True)
    root.deiconify()
    previous = None
    with httpx.Client(trust_env=False, timeout=1, follow_redirects=False) as client:

        def refresh():
            nonlocal previous
            try:
                response = client.get(
                    "http://127.0.0.1:8765/watch",
                    headers={"Authorization": "Bearer " + token.strip()},
                )
                if response.status_code == 401:
                    status.config(text="观战口令无效或观战未开启，请重新打开窗口")
                    return
                response.raise_for_status()
                data = response.json()
                title, body = describe(data)
                status.config(text=f"只读观战    席位 {data['seat']}     |     {title}")
                if body != previous:
                    panel.config(state="normal")
                    panel.delete("1.0", "end")
                    panel.insert("1.0", body)
                    panel.config(state="disabled")
                    previous = body
                if data["status"] in ("finished", "stopped"):
                    return
            except (httpx.HTTPError, ValueError, KeyError):
                status.config(text="正在重新连接本机裁判…")
            root.after(650, refresh)

        root.after(0, refresh)
        root.mainloop()


if __name__ == "__main__":
    main()
