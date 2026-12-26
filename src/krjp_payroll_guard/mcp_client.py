"""Role-separated stdio MCP client helpers for read-only and guarded-write servers."""

from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _base_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    src_dir = str(Path(__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else src_dir
    if extra:
        env.update(extra)
    return env


@asynccontextmanager
async def connect_readonly_mcp() -> AsyncIterator[ClientSession]:
    """Spawn and connect to the isolated Read-Only MCP server over stdio."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "krjp_payroll_guard.mcp_readonly"],
        env=_base_env(),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


@asynccontextmanager
async def connect_write_mcp(db_path: str | Path, approval_secret: str) -> AsyncIterator[ClientSession]:
    """Spawn and connect to the Guarded-Write MCP server over stdio."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "krjp_payroll_guard.mcp_write"],
        env=_base_env(
            {
                "PAYROLL_DB_PATH": str(db_path),
                "PAYROLL_APPROVAL_SECRET": approval_secret,
            }
        ),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


async def call_json_tool(session: ClientSession, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call an MCP tool and parse its JSON TextContent payload."""
    result = await session.call_tool(name, arguments)
    if result.is_error:
        raise RuntimeError(f"MCP tool '{name}' failed: {result.content}")
    text = "".join(getattr(block, "text", "") for block in result.content)
    return json.loads(text)
