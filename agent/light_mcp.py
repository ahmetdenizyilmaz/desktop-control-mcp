"""The few messages of MCP that a host program needs, in place of the whole
library: hello, list the tools, call one. Loading the library takes longer
than most desktop actions (1.1 s of the 1.3 s this engine needed to start),
and TesaWorks starts the engine anew for every job.

Only used when a host set AGI_AGENT_OWNER. Every other client gets the real
library through mcp_bridge as before.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace


def tool(name: str, description: str, input_schema):
    """claude_agent_sdk.tool, as far as this engine uses it."""
    return lambda handler: SimpleNamespace(name=name, description=description,
                                           input_schema=input_schema, handler=handler)


def create_sdk_mcp_server(*_, **__):
    return None                         # only the app itself has a use for it


types = SimpleNamespace(
    Tool=lambda **k: k,
    TextContent=lambda **k: k,
    ImageContent=lambda **k: k,
)


class Server:
    def __init__(self, name: str, instructions: str = ""):
        self.name, self.instructions = name, instructions
        self._list = self._call = None

    def list_tools(self):
        return lambda f: setattr(self, "_list", f) or f

    def call_tool(self):
        return lambda f: setattr(self, "_call", f) or f

    async def _answer(self, method: str, params: dict) -> dict | None:
        if method == "initialize":
            return {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.name, "version": "1"},
                    "instructions": self.instructions}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": await self._list()}
        if method == "tools/call":
            try:
                content = await self._call(str(params.get("name")), params.get("arguments") or {})
                return {"content": content, "isError": False}
            except Exception as e:
                return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        return None

    def serve(self, lines, out) -> None:
        """One message a line, until the client closes the pipe."""
        loop = asyncio.new_event_loop()
        try:
            for line in lines:
                try:
                    message = json.loads(line)
                    asked, method = message.get("id"), message.get("method")
                except (ValueError, AttributeError):
                    continue
                if asked is None or not method:
                    continue                        # a notice, or a reply: nothing to say
                params = message.get("params")
                result = loop.run_until_complete(self._answer(method, params if isinstance(params, dict) else {}))
                reply = {"jsonrpc": "2.0", "id": asked}
                reply |= {"result": result} if result is not None else \
                    {"error": {"code": -32601, "message": f"Method not found: {method}"}}
                out.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8", "replace"))
                out.flush()
        finally:
            loop.close()


def pipes():
    """(the client's messages, where to answer). Whatever a library prints from
    here on goes to stderr, not into the protocol."""
    out = sys.stdout.buffer
    sys.stdout = sys.stderr
    return sys.stdin, out
