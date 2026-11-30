# graphwright

Standalone MCP server version of the `/graphify` skill. Any MCP client can build and query
graphify knowledge graphs. You don't need the skill installed.

The skill is a runbook that an agent follows step by step, calling the `graphifyy` library. Upstream's
own MCP server (`graphify --mcp`) can only query a graph that was already built. This server
turns the build steps into tools and also serves every upstream query tool.

## Tools

| Tool | Skill step |
|------|-----------|
| `build_graph(path, directed?, semantic_files?, html?, force?)` | Steps 2–4.5, 6, cost tracker: detect files, AST-extract code, cluster, write `graph.json`, `GRAPH_REPORT.md`, `graph.html` |
| `semantic_plan(path, chunk_size?)` | Step 3 Part B: returns chunks, chunk paths and the extraction prompt for docs/papers/images |
| `label_communities(path, labels)` | Step 5: names communities, then regenerates the report, JSON and HTML |
| `query_graph`, `get_node`, `get_neighbors`, `get_community`, `god_nodes`, `graph_stats`, `shortest_path`, `affected`, `get_section`, `list_prs`, `get_pr_impact`, `triage_prs` | Upstream `graphify.serve`. Pass `project_path=<path>` |

Resources `graphify://report|stats|god-nodes|surprises|audit|questions` are served for the default graph.

Code needs no LLM and no API key. For docs/papers/images, call `semantic_plan`. Then run its prompt
once per chunk (the agent writes each `chunk_path`). Then call `build_graph(semantic_files=[...])`.

## Install

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e .
```

Register with Claude Code:

```bash
claude mcp add graphwright -- /ABS/PATH/graphwright/.venv/bin/graphwright
```

You can pass an optional argument: a default `graph.json` path. Without it, the default is
`./graphify-out/graph.json`.

## Skill (auto-trigger)

[`skills/graphwright/SKILL.md`](skills/graphwright/SKILL.md) tells the agent to use the graph first for any
codebase question. It works in Claude Code and Kiro. Install it after registering the server:

```bash
cp -R skills/graphwright ~/.claude/skills/
```

```bash
cp -R skills/graphwright ~/.kiro/skills/
```

A skill is used only when a question matches its description. To make sure it's used from the first question,
add an always-loaded rule. In Claude Code, put this line in `~/.claude/CLAUDE.md`. In Kiro, put it in
`~/.kiro/steering/graphwright.md` with `inclusion: always` front matter:

> For any question about a codebase (architecture, how something works, call paths, data flow, file
> relationships, change impact), invoke the `graphwright` skill first, before grepping or reading files.

## Test

```bash
.venv/bin/python test_e2e.py
```

## Not included (skill features left out)

`--update` incremental manifest, semantic cache, Gemini backend, GitHub clone/merge, video transcription,
`--watch`, Obsidian/wiki/Neo4j/FalkorDB/SVG/GraphML exports. You can still run these through the `graphify` CLI
that ships in the same venv.

The server reuses private `graphify.serve` internals. That is why `graphifyy` is pinned to `0.9.120`. Re-run the
test before you bump it.
