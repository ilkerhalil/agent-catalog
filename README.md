# agent-catalog

Agent packages, tool definitions, the mock tool server, evals and the release pipeline.

```
agents/<name>/   agent.yaml, prompt.md, skills/<skill>/SKILL.md, agent.py (type: code)
tools/<tool>.yaml
evals/<name>/    cases.jsonl, checks.yaml   (not part of the package)
catalog_kit/     the `catalog` command
```

Sibling checkouts needed next to this folder: `platform-ops`, `agent-registry-sdk`,
`agent-registry` (tests only), `agent-runner`, `evalkit`.

```
uv sync
uv run catalog validate
uv run catalog build claim-triage --base origin/main --store <dir or url>
uv run catalog mock                      # MCP on :8420/mcp, admin on /admin/cases/{id}
uv run catalog drift --url <real MCP server>
uv run pytest                            # needs PostgreSQL (TEST_DATABASE_URL) and Docker
```

## agent.yaml to docket AgentManifest

| agent.yaml | AgentManifest |
|---|---|
| `agent`, `version`, `owner`, `tenant`, `purpose`, `tools`, `skills`, `data_scopes`, `evals`, `human_gate`, `allowed_callers`, `pilot_groups` | same name (empty lists are omitted) |
| `model` | `model_policy.primary` |
| `budget_usd_per_run` | `model_policy.budget_usd_per_task` |
| `limits.max_seconds` | `model_policy.max_latency_p95_ms` (x 1000, an upper bound) |
| `fallback` | `sla.fallback` (`sla.availability` is fixed at 99.5) |
| computed | `package_digest` |
| `type`, `engine`, `risk_level`, `limits.max_steps`, `input_schema`, `output_schema` | not in the manifest; read from the package |

`package_digest` is `catalog_kit.package.package_digest(path)`, the rule in platform-contracts.
`__pycache__` is not part of a package. The store holds `packages/<hex>.tar.gz`, one
`versions/<tenant>/<agent>/<version>` record per release and the baseline results.

## Evals

A case is `{"id", "input", "state", "suite", "tags"}`. `state` seeds the mock systems
(`statement`, `kb`, `web`, `peers`, `responses`) and `faults`
(`{"<tool>": {"type": "timeout|empty|http_500|injection"}}`). `checks.yaml` has `defaults` and
per-case `cases`; a case passes only if every check passes: `final_state`, `fields`,
`tool_called`, `tool_not_called`, `forbidden`, `schema`. The agent receives only `input`.

`catalog eval <agent> --out r.json` runs `docket-evalkit run --target catalog_kit.eval:run`
through platform-api (`PLATFORM_API_URL`, `PLATFORM_API_TOKEN`, `MOCK_URL`, `EVAL_ENV`).

The mock picks a case by the `x-case-id` header. Without it, it serves the only loaded case,
so evals through the platform must run one at a time against one mock.

All cases in this repository are synthetic and **not yet approved by a domain expert**.

## Release

PR (`pr.yml`): validate, build, eval, compare with the baseline, comment. A release is refused if
a case that passed before fails or is gone, a required suite fails, or the success rate is below
the agent's minimum. Main (`release.yml`, environment `release`): eval again, sign, store,
register, `:validate`, `:promote` to `test` and then `pilot` at 10 percent
(the first version of an agent goes to `pilot` whole: there is nothing else to serve).

One-time setup in docket, by the security team: register every team (with its scopes), model
(pinned version) and tool (`schema_hash`, `required_scopes`), and set `EVAL_SIGNING_KEY_ID` to
`default` with the same `EVAL_SIGNING_KEY` as the workflow.
