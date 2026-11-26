"""Standalone graphify MCP server.

The graphify skill is an agent-driven runbook around the `graphifyy` library:
detect -> AST extract -> (agent) semantic extract -> build -> cluster -> report
-> label -> HTML. Upstream `graphify.serve` only *queries* an already-built
graph. This server exposes the build steps as MCP tools too, so any MCP client
can build and query graphs without the skill installed.

Tools added here: build_graph, semantic_plan, label_communities.
Tools reused from graphify.serve: query_graph, get_node, get_neighbors,
get_community, god_nodes, graph_stats, shortest_path, affected, get_section, ...
Every query tool accepts `project_path` (the folder that contains graphify-out/).
"""
from __future__ import annotations

import asyncio
import glob
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import mcp.server as _mcp_server
from mcp import types
from mcp.server.stdio import stdio_server

import graphify
from graphify import serve as _serve

OUT = "graphify-out"
HTML_NODE_LIMIT = 5000  # skill rule: never render HTML above 5,000 nodes without warning
SPEC_PATH = Path(graphify.__file__).parent / "skills" / "claude" / "references" / "extraction-spec.md"


# ---------------------------------------------------------------- pipeline

def _out(root: Path) -> Path:
    d = root / OUT
    d.mkdir(parents=True, exist_ok=True)
    return d


def _root(path: str) -> Path:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    return root


def _detect(root: Path) -> dict:
    from graphify.detect import detect
    from graphify.watch import _read_build_excludes, _read_build_gitignore
    out = _out(root)
    return detect(root, extra_excludes=_read_build_excludes(out), gitignore=_read_build_gitignore(out))


def _load_semantic(files: list[str]) -> dict:
    """Merge agent-written chunk JSON files (extraction-spec.md format)."""
    nodes, edges, hyper, tin, tout = [], [], [], 0, 0
    seen = set()
    for f in files:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        for n in d.get("nodes", []):
            if n["id"] not in seen:
                seen.add(n["id"])
                nodes.append(n)
        edges += d.get("edges", [])
        hyper += d.get("hyperedges", [])
        tin += d.get("input_tokens", 0)
        tout += d.get("output_tokens", 0)
    for item in nodes + edges:
        item.setdefault("_origin", "semantic")  # keeps --update from treating them as AST (#2843)
    return {"nodes": nodes, "edges": edges, "hyperedges": hyper, "input_tokens": tin, "output_tokens": tout}


def _finish(root: Path, extraction: dict, detection: dict, directed: bool, labels: dict[int, str] | None,
            html: bool, force: bool, communities: dict[int, list[str]] | None = None) -> list[str]:
    """Steps 4-6 of the skill: build, cluster, analyze, export JSON/report/HTML."""
    from graphify.analyze import god_nodes, suggest_questions, surprising_connections
    from graphify.build import build_from_json
    from graphify.cluster import cluster, score_all
    from graphify.diagnostics import diagnose_extraction
    from graphify.export import to_html, to_json
    from graphify.report import generate

    out = _out(root)
    G = build_from_json(extraction, root=str(root), directed=directed)
    if G.number_of_nodes() == 0:
        raise ValueError("Graph is empty - extraction produced no nodes (unsupported files or failed extraction).")
    if communities is None:
        communities = cluster(G)
    cohesion = score_all(G, communities)
    gods = god_nodes(G)
    surprises = surprising_connections(G, communities)
    labels = labels or {cid: f"Community {cid}" for cid in communities}
    questions = suggest_questions(G, communities, labels)
    tokens = {"input": extraction.get("input_tokens", 0), "output": extraction.get("output_tokens", 0)}

    # to_json refuses to shrink an existing larger graph (#479) unless force=True.
    if not to_json(G, communities, str(out / "graph.json"), force=force, community_labels=labels):
        raise ValueError("Refused to shrink graphify-out/graph.json (existing graph has more nodes). "
                         "Pass force=true if files were intentionally deleted.")
    (out / "GRAPH_REPORT.md").write_text(
        generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, str(root),
                 suggested_questions=questions), encoding="utf-8")
    (out / ".graphify_labels.json").write_text(json.dumps({str(k): v for k, v in labels.items()}, ensure_ascii=False), encoding="utf-8")
    (out / ".graphify_analysis.json").write_text(json.dumps({
        "communities": {str(k): v for k, v in communities.items()},
        "cohesion": {str(k): v for k, v in cohesion.items()},
        "gods": gods, "surprises": surprises, "questions": questions, "directed": directed,
    }, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    lines = [f"Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges, {len(communities)} communities",
             f"Tokens: {tokens['input']:,} in / {tokens['output']:,} out"]
    if html:
        if G.number_of_nodes() > HTML_NODE_LIMIT:
            lines.append(f"HTML skipped: {G.number_of_nodes()} nodes > {HTML_NODE_LIMIT}. Run `graphify export html` to get the aggregated view.")
        else:
            to_html(G, communities, str(out / "graph.html"), community_labels=labels)
            lines.append(f"HTML: {out / 'graph.html'}")
    health = diagnose_extraction(extraction, directed=directed, root=str(root))
    flags = [f"{health[k]} {label}" for k, label in (
        ("dangling_endpoint_edges", "dangling-endpoint edges"),
        ("missing_endpoint_edges", "missing-endpoint edges"),
        ("self_loop_edges", "self-loop edges"),
    ) if health.get(k, 0)]
    lines.append("GRAPH HEALTH WARNING: " + "; ".join(flags) if flags else "Graph health: OK")

    lines.append("\nGod nodes:")
    lines += [f"  - {g.get('label', g.get('id'))} (degree {g.get('degree', '?')})" for g in gods]
    lines.append("Surprising connections:")
    lines += [f"  - {json.dumps(s, default=str, ensure_ascii=False)[:300]}" for s in surprises]
    lines.append("Suggested questions:")
    lines += [f"  - {q.get('question', q) if isinstance(q, dict) else q}" for q in questions]
    lines.append("Communities (members, cohesion) - name them with label_communities:")
    for cid, members in sorted(communities.items()):
        sample = ", ".join(str(G.nodes[m].get("label", m)) for m in members[:8])
        lines.append(f"  {cid}: [{labels.get(cid)}] n={len(members)} cohesion={cohesion.get(cid, 0):.3f} :: {sample}")
    return lines


def build_graph(path: str, directed: bool = False, semantic_files: list[str] | None = None,
                html: bool = True, force: bool = False) -> str:
    from graphify.extract import collect_files, extract

    root = _root(path)
    out = _out(root)
    detection = _detect(root)
    if not detection.get("total_files"):
        return f"No supported files found in {root}."
    files = detection.get("files", {})
    lines = [f"Corpus: {detection['total_files']} files, ~{detection.get('total_words', 0):,} words  ({root})"]
    lines += [f"  {cat}: {len(fl)}" for cat, fl in files.items() if fl]
    if detection.get("skipped_sensitive"):
        lines.append(f"Skipped as sensitive: {detection['skipped_sensitive']}")
    if detection.get("total_files", 0) > 500 or detection.get("total_words", 0) > 2_000_000:
        lines.append("WARNING: large corpus (>500 files or >2M words); consider building a subfolder.")

    code = []
    for f in files.get("code", []):
        p = Path(f)
        code.extend(collect_files(p) if p.is_dir() else [p])
    ast = extract(code, cache_root=root, root=root) if code else {"nodes": [], "edges": []}
    for item in ast["nodes"] + ast["edges"]:
        item.setdefault("_origin", "ast")

    sem = _load_semantic(semantic_files or [])
    seen = {n["id"] for n in ast["nodes"]}
    extraction = {
        "nodes": ast["nodes"] + [n for n in sem["nodes"] if n["id"] not in seen],
        "edges": ast["edges"] + sem["edges"],
        "hyperedges": sem["hyperedges"],
        "input_tokens": sem["input_tokens"], "output_tokens": sem["output_tokens"],
    }
    lines.append(f"Extraction: {len(ast['nodes'])} AST nodes + {len(sem['nodes'])} semantic nodes")
    n_sem_files = sum(len(files.get(c, [])) for c in ("document", "paper", "image"))
    if n_sem_files and not semantic_files:
        lines.append(f"NOTE: {n_sem_files} docs/papers/images were not semantically extracted. "
                     "Call semantic_plan, extract them, then rebuild with semantic_files.")

    # Kept (the skill deletes these) so label_communities can re-render without re-extracting.
    (out / ".graphify_extract.json").write_text(json.dumps(extraction, ensure_ascii=False, default=str), encoding="utf-8")
    (out / ".graphify_detect.json").write_text(json.dumps(detection, ensure_ascii=False, default=str), encoding="utf-8")

    lines += _finish(root, extraction, detection, directed, None, html, force)
    _track_cost(out, extraction, detection)
    lines.append(f"\nOutputs in {out}: graph.json, GRAPH_REPORT.md" + (", graph.html" if html else ""))
    return "\n".join(lines)


def semantic_plan(path: str, chunk_size: int = 22) -> str:
    """Skill Step 3 Part B, without dispatching agents: return chunks + the extraction prompt."""
    root = _root(path)
    out = _out(root)
    files = _detect(root).get("files", {})
    todo = [f for c in ("document", "paper", "image") for f in files.get(c, [])]
    if not todo:
        return "No docs/papers/images: code-only corpus needs no semantic extraction. Call build_graph directly."
    images = set(files.get("image", []))
    chunks, cur = [], []
    for f in sorted(todo):
        if f in images:
            chunks.append([f])  # vision needs its own context
            continue
        cur.append(f)
        if len(cur) >= chunk_size:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    for stale in out.glob(".graphify_chunk_*.json"):
        stale.unlink()
    plan = [{"chunk": i + 1, "chunk_path": str(out / f".graphify_chunk_{i + 1:02d}.json"), "files": c}
            for i, c in enumerate(chunks)]
    return json.dumps({
        "instructions": ("For each chunk, run the prompt below (ideally one parallel subagent per chunk), "
                         "substituting FILE_LIST, CHUNK_NUM, TOTAL_CHUNKS, DEEP_MODE (true/false) and CHUNK_PATH. "
                         "Then call build_graph with semantic_files = every chunk_path that was written."),
        "chunks": plan,
        "prompt": SPEC_PATH.read_text(encoding="utf-8"),
    }, indent=2, ensure_ascii=False)


def label_communities(path: str, labels: dict[str, str], html: bool = True) -> str:
    """Skill Step 5: apply 2-5 word community names, regenerate report/graph.json/HTML."""
    root = _root(path)
    out = root / OUT
    try:
        extraction = json.loads((out / ".graphify_extract.json").read_text(encoding="utf-8"))
        detection = json.loads((out / ".graphify_detect.json").read_text(encoding="utf-8"))
        analysis = json.loads((out / ".graphify_analysis.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "No build sidecars in graphify-out/. Run build_graph first."
    communities = {int(k): v for k, v in analysis["communities"].items()}
    names = {cid: f"Community {cid}" for cid in communities} | {int(k): v for k, v in labels.items()}
    lines = _finish(root, extraction, detection, analysis.get("directed", False), names, html,
                    force=False, communities=communities)
    return "Labels applied.\n" + "\n".join(lines)


def _track_cost(out: Path, extraction: dict, detection: dict) -> None:
    p = out / "cost.json"
    cost = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"runs": [], "total_input_tokens": 0, "total_output_tokens": 0}
    tin, tout = extraction.get("input_tokens", 0), extraction.get("output_tokens", 0)
    cost["runs"].append({"date": datetime.now(timezone.utc).isoformat(), "input_tokens": tin,
                         "output_tokens": tout, "files": detection.get("total_files", 0)})
    cost["total_input_tokens"] += tin
    cost["total_output_tokens"] += tout
    p.write_text(json.dumps(cost, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- MCP wiring

_PATH = {"path": {"type": "string", "description": "Absolute path of the folder to graph (graphify-out/ is written inside it)"}}
BUILD_TOOLS = [
    types.Tool(name="build_graph",
               description=("Build a knowledge graph of a folder: detect files, AST-extract code (no LLM, no API key), "
                            "merge optional semantic chunks, cluster communities, write graph.json, GRAPH_REPORT.md and "
                            "graph.html under <path>/graphify-out. Returns god nodes, surprising connections, suggested "
                            "questions and communities to name. Then query with project_path=<path>."),
               inputSchema={"type": "object", "required": ["path"], "properties": _PATH | {
                   "directed": {"type": "boolean", "default": False, "description": "Preserve edge direction source->target"},
                   "semantic_files": {"type": "array", "items": {"type": "string"},
                                      "description": "Chunk JSON paths written per semantic_plan (docs/papers/images)"},
                   "html": {"type": "boolean", "default": True},
                   "force": {"type": "boolean", "default": False, "description": "Allow overwriting a larger existing graph.json"},
               }}),
    types.Tool(name="semantic_plan",
               description=("For docs/papers/images: return extraction chunks with their chunk_path and the graphify "
                            "extraction prompt. Run the prompt per chunk, then build_graph(semantic_files=[...])."),
               inputSchema={"type": "object", "required": ["path"], "properties": _PATH | {
                   "chunk_size": {"type": "integer", "default": 22}}}),
    types.Tool(name="label_communities",
               description="Name communities (2-5 words each, e.g. {\"0\": \"Auth Flow\"}) and regenerate report, graph.json and HTML.",
               inputSchema={"type": "object", "required": ["path", "labels"], "properties": _PATH | {
                   "labels": {"type": "object", "additionalProperties": {"type": "string"}},
                   "html": {"type": "boolean", "default": True}}}),
]
_BUILD_HANDLERS = {"build_graph": build_graph, "semantic_plan": semantic_plan, "label_communities": label_communities}


def _upstream_callbacks(graph_path: str) -> dict:
    """Build graphify's own query server and capture its mcp 2.x on_* callbacks."""
    captured: dict = {}

    class _Capture(_mcp_server.Server):
        def __init__(self, name, **kw):
            captured.update(kw)
            super().__init__(name, **kw)

    real = _mcp_server.Server
    _mcp_server.Server = _Capture  # _build_server imports Server at call time
    try:
        _serve._build_server(graph_path)
    finally:
        _mcp_server.Server = real
    if "on_call_tool" not in captured:
        raise RuntimeError("Unsupported mcp version: graphwright needs mcp>=2 (constructor callbacks).")
    return captured


def make_server(graph_path: str | None = None) -> _mcp_server.Server:
    up = _upstream_callbacks(graph_path or _serve._default_graph_json())

    async def on_list_tools(ctx, params):
        res = await up["on_list_tools"](ctx, params)
        return types.ListToolsResult(tools=BUILD_TOOLS + list(res.tools))

    async def on_call_tool(ctx, params):
        fn = _BUILD_HANDLERS.get(params.name)
        if fn is None:
            return await up["on_call_tool"](ctx, params)
        try:
            text = await asyncio.to_thread(fn, **dict(params.arguments or {}))
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)])
        except Exception as exc:  # report, never crash the stdio server
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"{params.name} failed: {exc}")], isError=True)

    callbacks = {k: v for k, v in up.items() if k.startswith("on_")} | {"on_list_tools": on_list_tools, "on_call_tool": on_call_tool}
    return _mcp_server.Server("graphwright", version=up.get("version", ""), **callbacks)


def main() -> None:
    server = make_server(sys.argv[1] if len(sys.argv) > 1 else None)

    async def run() -> None:
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())

    _serve._filter_blank_stdin()  # upstream guard against clients that send blank lines
    asyncio.run(run())


if __name__ == "__main__":
    main()
