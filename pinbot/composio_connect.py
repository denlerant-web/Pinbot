"""Run Composio tools through Composio Connect's MCP with the consumer key (ck_...).

Uses the Pinterest connection Denis made in Composio Connect, like his previous service.
"""
import json

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from .settings import env

URL = "https://connect.composio.dev/mcp"


class ConnectError(RuntimeError):
    pass


def _result_json(res) -> dict:
    if getattr(res, "structuredContent", None):
        return res.structuredContent
    for block in getattr(res, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                raise ConnectError(text[:500])
    raise ConnectError("empty response from Composio Connect")


async def _call(tool: str, args: dict, url: str) -> dict:
    from .composio_publisher import connect_key
    http = create_mcp_http_client(headers={"x-consumer-api-key": connect_key()},
                                  timeout=httpx2.Timeout(120))
    async with Client(streamable_http_client(url, http_client=http)) as c:
        res = await c.call_tool(tool, args)
    if getattr(res, "isError", False):
        raise ConnectError(str(_result_json(res))[:500])
    return _result_json(res)


def execute(slug: str, arguments: dict, url: str = URL) -> dict:
    """Run one Composio tool; returns its `data` or raises with Composio's error."""
    out = anyio.run(_call, "COMPOSIO_MULTI_EXECUTE_TOOL",
                    {"tools": [{"tool_slug": slug, "arguments": arguments}],
                     "sync_response_to_workbench": False}, url)
    data = out.get("data", out)
    results = data.get("results") or []
    if not results:
        raise ConnectError(f"{slug}: {str(out)[:400]}")
    resp = results[0].get("response", results[0])
    if not resp.get("successful", False):
        raise ConnectError(f"{slug}: {resp.get('error') or str(resp)[:400]}")
    return resp.get("data") or {}
