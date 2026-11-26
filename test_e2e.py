"""End-to-end check: spawn the server over stdio, build a tiny corpus, query it.

Run: .venv/bin/python test_e2e.py
"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).parent


def make_corpus(root: Path) -> None:
    (root / "db.py").write_text("class Database:\n    def connect(self):\n        return 1\n")
    (root / "auth.py").write_text(
        "from db import Database\n\nclass AuthModule:\n    def login(self, user):\n"
        "        return Database().connect()\n\ndef logout():\n    return AuthModule().login(None)\n")
    (root / "api.py").write_text("from auth import AuthModule, logout\n\ndef handler():\n    AuthModule().login('x')\n    logout()\n")


def text(res) -> str:
    return "\n".join(c.text for c in res.content if hasattr(c, "text"))


async def main() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        make_corpus(root)
        params = StdioServerParameters(command=sys.executable, args=[str(HERE / "graphwright.py")])
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            for need in ("build_graph", "semantic_plan", "label_communities", "query_graph", "shortest_path", "god_nodes"):
                assert need in names, f"missing tool {need}: {names}"

            out = text(await s.call_tool("build_graph", {"path": str(root)}))
            print(out[:1500])
            assert "Graph:" in out and (root / "graphify-out" / "graph.json").exists(), out
            assert (root / "graphify-out" / "graph.html").exists()

            plan = text(await s.call_tool("semantic_plan", {"path": str(root)}))
            assert "code-only" in plan, plan

            cids = json.loads((root / "graphify-out" / ".graphify_analysis.json").read_text())["communities"]
            lab = text(await s.call_tool("label_communities", {"path": str(root), "labels": {k: f"Group {k}" for k in cids}}))
            assert "Labels applied" in lab, lab
            assert "Group" in (root / "graphify-out" / "GRAPH_REPORT.md").read_text()

            q = text(await s.call_tool("query_graph", {"question": "how does login reach the database", "project_path": str(root)}))
            print("--- query ---\n" + q[:800])
            assert "AuthModule" in q or "login" in q, q

            p = text(await s.call_tool("shortest_path", {"source": "handler", "target": "Database", "project_path": str(root)}))
            print("--- path ---\n" + p[:500])
            stats = text(await s.call_tool("graph_stats", {"project_path": str(root)}))
            assert "node" in stats.lower(), stats
    print("\nE2E OK")


asyncio.run(main())
