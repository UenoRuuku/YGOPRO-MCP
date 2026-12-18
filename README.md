# YGOEngine-MCP

支持两种模式。联机玩家连接已有的原版 YGOPro 单局或 Match 房，由房主的服务端裁决。本地裁判使用原版 `ygopro-core` 管理两名 MCP 玩家。两种模式都可以使用原来的 Agent Runner 和只读观战窗口。

## 真人开房，AI 加入

1. 真人在原版 YGOPro 中创建局域网 **单局** 或 **Match** 房间。双方使用相同的 OCG 卡库和禁限表。首次联调建议关闭计时或给足思考时间。模型每次决策都可能消耗数秒甚至更久。
2. AI 一侧完成文末的 Python 环境和依赖安装，配置本机原版资源。联机模式无需编译本地 DLL。双击 `Join-Room.cmd`，按提示输入房主 IP、端口和房间密码。同机测试使用 `127.0.0.1`，默认端口 `7911`，空密码直接回车。不要同时启动占用同一 MCP 端口的本机裁判。
3. 看到 `joined single duel` 或 `joined Match` 后，双击 `Run-Agent.cmd`，选择已登录的 Agent，输入 **Agent 1** 口令和策略。它会组卡并向房主提交准备。房间里会显示 `[AI] Agent`。真人按原版流程选卡组、准备、开始。猜拳、先后攻和整局操作都交给 Agent。
4. 想看自己 AI 的操作时，双击 `Watch-Agent.cmd`，只给观看者 **Viewer 1** 口令。保持联机窗口和 Runner 运行。结束后关闭联机窗口，再启动即可加入下一局。

也可用命令行指定地址、显示名和端口。`--password` 会私下询问密码，空密码可省略这个选项。`--watch` 开启只读观战。

```powershell
.\.venv\Scripts\python.exe -m ygo.online 127.0.0.1 --port 7911 --name Ruuku --password --watch --replay-dir replays
```

- 协议版本为 `0x1362`，支持局域网和允许 AI 加入的兼容直连单局和 Match 房。尚未接入平台登录、匹配、排位、双打和断线重连。
- 联机地址和密码由启动者提供。原版 TCP 协议没有加密，请使用可信网络和独立的房间密码。MCP 只监听本机，只有一个玩家席。Agent 无法通过工具指定服务器、发送任意网络包、读取聊天或取得录像。服务端负责规则和胜负，仍需信任房主。
- 直接接 MCP 时，`connecting` 等待入房，`building` 组卡准备，`opening` 处理猜拳和先后攻，`playing` 对局。只有当前 `prompt` 可回答。发送成功后继续轮询，服务端拒绝时会返回 `reason`，重新选择须使用新令牌。`seconds_left` 是本方收到的倒计时估计值，最终以服务端为准。召唤、连锁结算等时点可能先收到选择提示，随后才收到完整场面。若 `board.stats_pending_refresh` 为真，攻防为上次同步值。`finished` 表示已收到胜负，`stopped` 表示连接或协议异常。

### Match 换备与联机录像

房主选择 Match 后，客户端会自动识别赛制。初次组卡时请准备副卡组。只需启动一次 Runner，首局进行猜拳，后续由服务器通知有权选择先后攻的一方。`match.game` 是局号，`match.games` 是按本方视角排列的各局结果。`game_over` 表示本局结束，仍需继续轮询，直到 `finished` 才算整场结束。

- `siding` 表示可换备。Agent 可参考本方 `last_board` 和 `my_deck()`，通过 `submit_deck` 提交三组完整清单，再调用 `ready()` 确认。保留现状时可以直接 `ready()`。使用 Runner 的 Agent 在换备时返回三组卡号数组即可，不换牌时原样返回。每组张数和三个区域合计的每个卡号数量都必须保持不变。
- `side_rejected` 表示房主拒绝了换备。客户端恢复本方上一局的清单，Agent 可以重新提交。观看者只能看到比分和换备状态，无法读取副卡组或进行换备。
- `Join-Room.cmd` 默认将服务器发来的有效 YRP2 录像按局号保存在 `replays/Online-日期-时间-随机标识/`。直接运行 `ygo.online` 时用 `--replay-dir` 启用。整场结束前不会写盘，服务器未下发的录像无法补录。录像可用相同版本的原版 YGOPro 打开。仅在信任的房间启用录像，完整录像包含双方卡组和未公开信息。
- Runner 的 `--limit` 适用于整次启动，默认 300 次。长对局可按可接受的模型用量调高上限，或在同一联机窗口存活时使用原口令恢复。服务器会继续计时。

## 本机开始

1. 默认读取 `%APPDATA%\MyCardLibrary\ygopro`。如需修改，双击 `Select-Resources.cmd`，依次选择原版根目录、Lua 目录和卡图目录。取消任一步会保留原配置。重启裁判后生效。
2. 双击 `Start-Referee.cmd`。裁判控制台会显示两个随机口令。每个客户端只配置自己的口令。控制台由主持人保管。
3. 两名玩家分别组卡并准备。双方锁定后随机分配先攻，裁判独立洗牌。每次运行只管理一局，结束后重新启动以更换口令。

## 用已有的 AI Agent 自动打完一局

完成文末的源码构建后，可以让本机 Runner 负责等待和唤醒。每席只启动一个 Runner。对手仍可直接使用原有 MCP 工具。

1. 主持人双击 `Start-Referee-Watch.cmd`，保管两个 Agent 口令和两个 Viewer 口令。
2. 在已经登录相应 CLI 的环境中双击 `Run-Agent.cmd`，选择 `1`（Codex CLI）或 `2`（Claude Code）。输入本席 **Agent** 口令，不会回显。用 Runner 时无需再给 CLI 配置裁判 MCP。
3. 输入一次策略，如“用青眼白龙组卡，尽量后攻突破对方场面”，或直接回车让 Agent 自行决定。Runner 会把第一套合法卡组立即锁定。第二席重复这一步和上一步，使用另一枚口令。保持裁判和两个 Runner 运行。
4. 人类只观战时，主持人负责启动和管理 Runner，观看者只拿对应的 **Viewer** 口令，双击 `Watch-Agent.cmd`。对局结束后两个 Runner 会报告各自的结果并退出。

Runner 每秒通过 `duel_state` 检查本席状态。等待期间不调用模型。组卡、查卡后继续决策以及本席收到 `prompt` 时才启动一次 Agent 调用，包括对手回合的连锁。内置适配器复用 CLI 登录，按席位新建本局专用会话，后续通过具体会话 ID 恢复。不会接管桌面聊天窗口或自动续接最近的工作会话。模型调用可能消耗宿主的额度，会话记录由宿主管理。

默认每次调用限时 180 秒，每次启动最多调用 300 次。连续 5 次无效回复、调用失败、连接断开或超过限制会退出本席，不会自动代选或认输。裁判仍在运行时可用原席位口令重新启动 Runner，从当前牌局继续，CLI 会重新开会话。命令行可以指定 `--timeout`、`--limit` 和 `--strategy`。口令可由可信进程通过 `YGO_PLAYER_TOKEN` 提供，避免写进命令行或脚本。

```powershell
.\.venv\Scripts\python.exe -m ygo.runner --host codex --strategy '用自己擅长的卡组参赛' --limit 150
```

### 接入其他宿主

已有 Agent 若支持程序调用，可用可信的本地适配程序接入，包括采用 DeepSeek 的宿主。将 `--bridge` 放在最后，后面跟程序和参数。适配程序每次在本席临时目录下启动一次，请给脚本使用绝对路径，需要跨次调用的会话 ID 由适配程序自行保存。

```powershell
.\.venv\Scripts\python.exe -m ygo.runner --bridge python C:\Agents\my_agent_bridge.py
```

标准输入为一行 UTF-8 JSON，含 `instructions`、`strategy`、本席 `state`、`my_deck`、最近最多四次 `searches` 和 `feedback`。标准输出只返回一个 JSON 对象。Runner 接受三种回复。

- `{"query":"青眼白龙","offset":0}` 查询公开卡库。
- `{"main":[...],"extra":[],"side":[]}` 提交卡号数组，主卡组 40–60 张。省略号需替换成实际卡号。
- `{"indices":[0]}` 提交当前提示的选择。宣言卡名或分配计数器遵循 `prompt.input`。

Runner 保管席位口令和一次性决策令牌，移除子进程环境中的 `YGO_` 变量。它只转发上述请求及必要的准备和读取操作。内置 Codex 适配器要求支持 `--ignore-user-config`，采用只读模式并关闭多项额外工具。Claude Code 适配器要求能关闭内置工具和其他 MCP，旧版可能需要升级。用户原有插件和自定义配置不保证沿用。

**本机临时目录不提供系统级隔离。** 只运行可信的 CLI 或适配程序。子进程仍使用当前账户权限并继承其他环境变量。如果两席共用账户，宿主记录可能包含双方手牌。正式比赛应分开管理各席的系统权限、宿主凭证和会话记录，隔离裁判与观看者，见下方权限边界。

## 直接连接 MCP

支持 Streamable HTTP 的客户端使用 `http://127.0.0.1:8765/mcp`，请求头为 `Authorization: Bearer <本席口令>`。仅限本机非浏览器客户端，不接受带 Origin 的请求。支持 stdio 的客户端可使用以下配置。按实际路径替换示例值，尽可能用客户端的密钥管理器传入口令。

```json
{
  "mcpServers": {
    "ygo-player": {
      "command": "C:\\YGOEngine-MCP\\.venv\\Scripts\\python.exe",
      "args": ["C:\\YGOEngine-MCP\\stdio_player.py"],
      "env": {"YGO_PLAYER_TOKEN": "<本席口令>"}
    }
  }
}
```

## 只看自己的 Agent

本项目由独立裁判运行对局。原版客户端仍可单独运行，但它不能直接操作这场 MCP 对局。默认启动方式不开放观战。需要人类观看本方 Agent 时，按下面步骤开启。

1. 主持人双击 `Start-Referee-Watch.cmd`，或运行 `.venv\Scripts\python.exe -m ygo.server --watch`。控制台分别显示两组 Agent 操作口令和 Viewer 观战口令，每局重新生成。
2. 主持人把 `Agent 1`、`Agent 2` 分别配置到受信任的牌手进程。只向对应的人类观看者分发 `Viewer 1` 或 `Viewer 2`。不要共享控制台或整屏截图。
3. 观看者双击 `Watch-Agent.cmd`，输入本方 **Viewer** 口令。只读窗口自动显示本方手牌、公开场面、双方 LP 和本方最近 24 次已执行的操作。关闭窗口不会暂停或结束决斗。

观战口令只允许请求 `GET /watch`，席位由口令决定。裁判不会向观看者发送候选动作、决策令牌、未公开的对方卡片或牌库顺序。使用观战口令调用 `/mcp`、提交动作、换席或投降，裁判都会拒绝。观战界面是单独的文字窗口，不包含原版 3D 棋盘。

**操作口令授予完整的席位权限。** 裁判无法区分使用同一操作口令的人和模型。若人类可读取操作口令、直接指挥 Agent、访问裁判进程或修改程序，就能绕过只读安排。需要严格禁止人工干预时，让可信主持人单独管理裁判和 Agent，并将观看者与这些进程和控制通道隔离。

## 原版 YGOPro 录像

用 `Start-Referee.cmd` 或 `Start-Referee-Watch.cmd` 启动时，裁判默认在赛后生成一份 `.yrp`（YRP2）。裁判优先保存到所选 YGOPro 根目录下的 `replay`，可以从原版客户端的录像列表打开。该目录不可写时，自动改存本项目的 `replays`。裁判控制台会显示实际保存路径。也可将文件拖到 `ygopro.exe` 上播放。回放时请使用与比赛一致的核心、卡库和脚本。

文件名含开局时间、先攻席位和结果。`P2-first-P1-win` 表示 Agent 2 先攻、Agent 1 获胜。投降时会附加 `surrender`，客户端可重播到投降前最后一个有效操作。引擎异常中止或裁判提前退出时不生成录像。保存出错不会改变裁判结果。

主持人可在启动时指定专用目录，或禁用录像。指定目录时只会写入该目录，写入失败会在裁判控制台报错。

```powershell
.\.venv\Scripts\python.exe -m ygo.server --watch --replay-dir 'D:\YGO-Replays'
.\.venv\Scripts\python.exe -m ygo.server --no-replay
```

**完整录像可以还原双方隐藏信息。** 开局时裁判在内存中保留原始随机种子和洗牌后的主卡组、额外卡组顺序，随后记录引擎接受的响应，包括自动跳过的空连锁。只在比赛结束后写入文件。MCP 和只读观战接口均不提供录像、文件路径或种子。需要保密时，请使用仅主持人可访问的目录或关闭录制。

## 牌手操作

| 工具 | 用途 |
|---|---|
| `search_cards(query, offset=0)` | 公开主卡库的名称、卡号、文本检索。每页 12 张 |
| `card_image(card_id)` | 按公开卡号读取 JPG 或 PNG，与对局状态无关 |
| `submit_deck(main, extra, side)` | 使用卡号数组提交或替换自己的清单。未使用的区域传 `[]`。校验 OCG 标记、数量、分区、同名与卡表限制及脚本存在性 |
| `my_deck()` | 自己当前提交的清单、锁定状态和适用卡表 |
| `ready()` | 锁定自己的清单，等待对手 |
| `duel_state()` | 获取本人视图。只有当前需要应答的玩家收到 `prompt` |
| `play(decision, indices)` | 传当前 `prompt.decision` 和 `choices` 中所选的 `index` 数组。排序时按期望次序传。宣言卡名和分配计数器按 `prompt.input` 传公开卡号或各选项的数量 |
| `surrender()` | 本席认输 |

例如当前 `prompt.choices` 中有 `{"action":"summon","index":3}`，调用 `play` 时传 `{"decision":"本次决策令牌","indices":[3]}`。返回下一状态。在组卡和换备阶段以外，没有 `prompt` 时等待后重读 `duel_state`。不要复用旧决策令牌。选区、表示形式、选择对象、连锁和阶段转换均按当前提示处理。引擎拒绝组合后重新读取提示。`finished` 表示决斗结束，`stopped` 表示引擎或提示解析失败，裁判已终止本局。

## 权限边界

- 每个口令绑定独立的 MCP 工具实例，工具参数不能切换席位。引擎和两个视图只在可信裁判进程中维护。卡片效果由选定的本地脚本及原版核心执行。工具不提供文件路径、Lua 执行、原始响应字节、存档回滚、随机种子或调试接口。
- 普通视图只给出牌库数量、对方手牌数量和公开场面。对方盖卡无卡号、攻防、效果和持续标识。检索选项去掉牌库序号并排序后再映射回引擎。效果要求展示卡片时按消息接收者分发。近期事件只保留已实现的公开事件和发给本人的提示。未识别的决策停止对局，不回传底层数据。
- **公平对局要求隔离 Agent 的其他能力。** 仅向模型开放本席 MCP。不要把裁判控制台、另一席口令、桌面控制、终端、文件读写、进程调试或共享会话交给牌手。具备本机同权限的 Agent 可以绕开协议。需要运行任意代码的牌手应放在单独受限的系统账户或沙箱内，凭证由可信宿主管理。裁判账户使用受信任且对牌手只读的程序、卡库、配置和脚本。对局期间不要更新资源。
- 本版使用原版主卡库 `cards.cdb` 和 `lflist.conf` 的首张卡表，按 OCG 过滤。暂未合并 `expansions`、压缩包或额外卡库。副卡组参与校验，单局没有换备阶段。部分复杂效果、复合事件、持续公开手牌、叠放素材和提示文本尚未完全呈现。未做全卡池或侧信道安全验证。

## 从源码构建

Windows x64，Python 3.11，Git，Visual Studio 2022 C++ x64 工具链及 Windows SDK。`upstream/ygopro` 固定原版客户端源码供核对，按上游构建方式独立固定 `upstream/ocgcore`。编译器使用独立核心目录。`build.py` 校验 Lua 5.4.8 压缩包的 SHA-256，然后编译核心与 `snapshot.cpp`。构建产物和机器配置保留在本地。无需训练版工程。

```powershell
git submodule update --init --depth 1
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe build.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试使用本机原版中文卡库、脚本和青眼白龙卡图。测试中的固定抽牌顺序只通过测试进程的 mock 提供。启动裁判的命令为 `.\.venv\Scripts\python.exe -m ygo.server`。
