"""Invoke an installed agent in a dedicated per-seat working directory."""

import asyncio
import json
import os
import shutil
from uuid import UUID


class AgentError(Exception):
    pass


class Agent:
    def __init__(self, host, directory, bridge=None, timeout=180):
        self.host = host
        self.directory = directory
        self.timeout = timeout
        self.session = None
        self.command = list(bridge or [host])
        exe = shutil.which(self.command[0])
        if not exe:
            raise AgentError("找不到 Agent 程序，请先安装并登录对应的 CLI。")
        self.command[0] = os.path.abspath(exe)
        self.env = {
            k: v for k, v in os.environ.items() if not k.upper().startswith("YGO_")
        }
        self.env["PWD"] = directory

    async def invoke(self, args, data=b""):
        process = await asyncio.create_subprocess_exec(
            *self.command,
            *args,
            cwd=self.directory,
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(self.timeout):
                out, _ = await process.communicate(data)
        except TimeoutError:
            raise AgentError("Agent 响应超时，未代打或认输。") from None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise AgentError(
                f"Agent 退出码 {process.returncode}，请检查登录状态、额度与 CLI 版本。"
            )
        return out.decode("utf-8", errors="replace")

    async def check(self):
        if self.host == "claude":
            help_text = await self.invoke(["--help"])
            if (
                "--tools" not in help_text.split()
                or "--strict-mcp-config" not in help_text
            ):
                raise AgentError(
                    "当前 Claude Code 缺少 --tools 或 --strict-mcp-config，请升级 CLI。"
                )
        elif self.host == "codex":
            help_text = await self.invoke(["exec", "--help"])
            if "--ignore-user-config" not in help_text:
                raise AgentError(
                    "当前 Codex CLI 缺少 --ignore-user-config，请升级 CLI。"
                )

    def args(self):
        if self.host == "codex":
            args = [
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--ignore-user-config",
                "--sandbox",
                "read-only",
            ]
            for feature in (
                "shell_tool",
                "unified_exec",
                "apps",
                "hooks",
                "memories",
                "multi_agent",
            ):
                args.extend(["--disable", feature])
            if self.session:
                args.extend(["resume", self.session])
            return [*args, "-"]
        if self.host == "claude":
            args = [
                "-p",
                "--output-format",
                "json",
                "--strict-mcp-config",
                "--tools",
                "",
                "--disable-slash-commands",
            ]
            if self.session:
                args.extend(["--resume", self.session])
            return args
        return []

    def extract(self, output):
        if self.host == "codex":
            session, text = None, None
            for line in output.splitlines():
                event = json.loads(line)
                if event["type"] == "thread.started":
                    session = event["thread_id"]
                elif (
                    event["type"] == "item.completed"
                    and event["item"]["type"] == "agent_message"
                ):
                    text = event["item"]["text"]
                elif event["type"] in ("turn.failed", "error"):
                    raise AgentError("Codex 执行失败，请检查 CLI 登录和配置。")
        elif self.host == "claude":
            result = json.loads(output)
            if result.get("is_error"):
                raise AgentError("Claude Code 执行失败，请检查 CLI 登录和配置。")
            session, text = result["session_id"], result["result"]
        else:
            return output
        session = str(UUID(session))
        if self.session and self.session != session:
            raise AgentError("Agent 返回了不同的会话，已停止。")
        self.session = session
        if not isinstance(text, str):
            raise AgentError("Agent 未返回最终消息。")
        return text

    async def ask(self, request):
        data = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
        output = await self.invoke(self.args(), data)
        try:
            return self.extract(output)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise AgentError("无法识别 CLI 会话输出，请检查版本。") from None
