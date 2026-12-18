"""stdio transport for a single MCP seat. No catalogue, paths or engine access."""

import json
import os
import sys

import httpx


def main():
    key = os.environ.pop("YGO_PLAYER_TOKEN")
    port = int(os.environ.get("YGO_REFEREE_PORT", "8765"))
    headers = {
        "Authorization": "Bearer " + key,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with httpx.Client(
        headers=headers, trust_env=False, follow_redirects=False, timeout=60
    ) as client:
        for line in sys.stdin.buffer:
            request = json.loads(line)
            try:
                resp = client.post(f"http://127.0.0.1:{port}/mcp", content=line)
                resp.raise_for_status()
                if "id" not in request:
                    continue
                answer = resp.json()
            except (httpx.HTTPError, ValueError):
                if "id" not in request:
                    continue
                answer = {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "error": {
                        "code": -32000,
                        "message": "Referee unavailable or access denied",
                    },
                }
            print(json.dumps(answer, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
