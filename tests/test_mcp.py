"""The MCP server over real stdio, as a local AI client reaches it: the tools are listed, a pack comes
back for a symbol, and an unsaved buffer shows up in the working tier's pack but not the saved one."""
import json
import shutil
import sys
from pathlib import Path

import anyio
from mcp import StdioServerParameters
from mcp.client.client import Client

FIXTURE = Path(__file__).parent.parent / "fixtures" / "incremental_update" / "repo"


def _text(result) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


def test_mcp_over_stdio(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    params = StdioServerParameters(command=sys.executable, args=[
        "-m", "contextcloud.mcp_server", "--repo", str(repo), "--index", str(tmp_path / "index.sqlite"), "--build"])

    async def session():
        async with Client(params, read_timeout_seconds=120) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert {"context", "where", "search", "save", "buffer", "model_audit", "witness", "counter_witness"} <= names
            # the model audit is off unless configured; reading the verdicts asks no model
            read = json.loads(_text(await client.call_tool("model_audit", {"ask": False})))
            assert read["status"] == "read" and read["contests"] == []
            pack = _text(await client.call_tool("context", {"focus": "payments.charge"}))
            assert "# Context for `payments.charge`" in pack and "orders.checkout" in pack
            # a witness for the certified call of charge in orders.py, and the pack with a one-line witness beside it
            line = next(i for i, text in enumerate((repo / "orders.py").read_text().splitlines(), 1) if "charge(" in text
                        and "import" not in text and "def " not in text)
            said = json.loads(_text(await client.call_tool("witness", {"file": "orders.py", "line": line})))
            assert said["certified"] and {a["rule"] for a in said["assumptions"]} >= {"rebound", "patched"}
            cw = json.loads(_text(await client.call_tool("counter_witness", {"file": "orders.py", "line": line})))
            assert cw["rule"] == "rebound" and cw["seen"] == "indexed"
            cw_text = _text(await client.call_tool("counter_witness", {"file": "orders.py", "line": line, "text": True}))
            assert cw_text.startswith("certain unless ") and "; today: " in cw_text
            assert "rests on:" in _text(await client.call_tool("context", {"focus": "payments.charge", "witness": True}))
            assert "rests on:" not in pack
            buffered = (repo / "orders.py").read_text() + "\n\ndef again(order):\n    return charge(order)\n"
            await client.call_tool("buffer", {"file": "orders.py", "text": buffered})
            working = _text(await client.call_tool("context", {"focus": "payments.charge", "tier": "working"}))
            saved = _text(await client.call_tool("context", {"focus": "payments.charge"}))
            assert "orders.again" in working and "orders.again" not in saved
    anyio.run(session)
