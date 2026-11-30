<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **Antigravity-Harness-HuB** (12860 symbols, 27884 relationships, 300 execution flows). Use the GitNexus MCP tools **when the `gitnexus` MCP server is connected**, or use the deterministic local CLI / AST fallback below when `gitnexus` MCP is not registered.

> Index stale? Run `node .gitnexus/run.cjs analyze` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? `npx gitnexus analyze` (npm 11 crash → `npm i -g gitnexus`; #1939).
> **Repository Stub Hygiene:** `gitnexus analyze` appends a generated block into `AGENTS.md` and creates `CLAUDE.md` (already gitignored). Immediately run `git checkout -- AGENTS.md` after `gitnexus analyze` in this repository to preserve the `< 1,000 B` pointer stub invariant (`test_repo_integrity.py`).

## MCP Mode vs Deterministic Local CLI Fallback

- **When `gitnexus` MCP server IS connected:** Call MCP tools `impact(...)`, `context(...)`, `detect_changes(...)`, `query(...)`, and `explain(...)` directly.
- **When `gitnexus` MCP server is NOT connected (First-Class Local Fallback):** Never guess or fabricate MCP outputs. Run deterministic local CLI & AST equivalents instead:
  - Index / freshness check: `node .gitnexus/run.cjs status` (or `npx gitnexus status`)
  - Upstream callers & symbol references: `rg -n "\bsymbolName\b" harness scripts workflows plugins tests`
  - AST symbol & syntax verification: `python scripts/audit_code.py` and `AppWorkflowStore` AST symbol grounding
  - Pre-commit change verification: `git diff --stat` and `python scripts/run_pytest_windows.py -q`

## Always Do (When `gitnexus` MCP Server Is Connected)

- **MUST run impact analysis before editing any symbol.** Before modifying a function, class, or method, run `impact({target: "symbolName", direction: "upstream"})` and report the blast radius (direct callers, affected processes, risk level) to the user.
- **MUST run `detect_changes()` before committing** to verify your changes only affect expected symbols and execution flows. For regression review, compare against the default branch: `detect_changes({scope: "compare", base_ref: "main"})`.
- **MUST warn the user** if impact analysis returns HIGH or CRITICAL risk before proceeding with edits.
- When exploring unfamiliar code, use `query({search_query: "concept"})` to find execution flows instead of grepping. It returns process-grouped results ranked by relevance.
- When you need full context on a specific symbol — callers, callees, which execution flows it participates in — use `context({name: "symbolName"})`.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method without first running `impact` on it.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit changes without running `detect_changes()` to check affected scope.

## Resources

| Resource | Use for |
|----------|---------|
| `gitnexus://repo/Antigravity-Harness-HuB/context` | Codebase overview, check index freshness |
| `gitnexus://repo/Antigravity-Harness-HuB/clusters` | All functional areas |
| `gitnexus://repo/Antigravity-Harness-HuB/processes` | All execution flows |
| `gitnexus://repo/Antigravity-Harness-HuB/process/{name}` | Step-by-step execution trace |

## CLI & Skills

| Task | Read this skill file |
|------|---------------------|
| Plan change with impact graph & PDG | `plugins/code/skills/gitnexus-plan/SKILL.md` |
| Execute plan with pre-edit impact checks | `plugins/code/skills/gitnexus-work/SKILL.md` |
| Safe PR/diff review & regression hunt | `plugins/code/skills/gitnexus-review/SKILL.md` |
| Understand architecture / "How does X work?" | `~/.agents/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `~/.agents/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `~/.agents/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `~/.agents/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `~/.agents/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `~/.agents/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
