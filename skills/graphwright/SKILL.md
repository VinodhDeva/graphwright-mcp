---
name: graphwright
description: Use FIRST for any question about a codebase or project - its architecture, how something works, what calls what, where X is defined, data flow, file relationships, impact of a change, or onboarding to an unfamiliar repo - and whenever a graphify-out/ folder exists. Builds and queries a persistent knowledge graph through the graphwright MCP server (graphify engine) instead of reading files one by one.
---

# graphwright

Answer codebase questions from a knowledge graph built by the `graphwright` MCP server.
Use the graph before grepping or reading many files. In this skill, the project root means the
absolute path of the repository or folder the question is about.

## 1. Check the tools

The tools come from the `graphwright` MCP server. Claude Code names them `mcp__graphwright__<tool>`.
If no graphwright tools are available, stop and tell the user to register the server. Then answer
with normal file tools.

```bash
claude mcp add -s user graphwright -- /ABS/PATH/graphwright-mcp/.venv/bin/graphwright
```

For Kiro, add the same command to `~/.kiro/settings/mcp.json` under `mcpServers.graphwright`.

## 2. Make sure a graph exists

- If `<project root>/graphify-out/graph.json` exists, go to step 3.
- Otherwise call `build_graph` with `path` set to the project root. Building code needs no LLM
  and no API key, so do not ask the user for one.
  - If the result warns about a large corpus (more than 500 files or 2M words), ask the user which subfolder to build first.
  - If it says docs, papers or images were not extracted, and the question needs them, call
    `semantic_plan`. Run its `prompt` once per chunk (one parallel subagent per chunk where
    possible). Each run writes its `chunk_path`. Then call `build_graph` again with
    `semantic_files` set to those paths.
- After a build, read the communities the result lists and name each in 2-5 words. Apply the names
  with `label_communities` in one call.
- Rebuild when the user says the code changed a lot, or the graph clearly misses files. Pass
  `force: true` only when files were deliberately deleted.

## 3. Answer from the graph

Pass `project_path` set to the project root on every query tool.

| Question | Tool |
|---|---|
| Broad question: "how does X work?" | `query_graph` (mode `bfs`) |
| Trace one flow | `query_graph` (mode `dfs`), or `seeds` set to known node names |
| How A connects to B | `shortest_path` |
| What a symbol is and touches | `get_node`, then `get_neighbors` |
| What a change would break | `affected` |
| Overview / where to start | `god_nodes`, `graph_stats`, `get_community` |

Rules:
- Answer only from what the tools return. Cite `source_location` (file and line).
- EXTRACTED edges are facts. Present INFERRED and AMBIGUOUS edges as unconfirmed.
- Never invent an edge. If the graph lacks the answer, say so, then read the specific files it points to.
- End with one follow-up the graph can answer, for example "this connects to X - go deeper?"
