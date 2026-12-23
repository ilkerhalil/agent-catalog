# agent-catalog

Agent packages, tool definitions, the mock tool server, evals and the release pipeline.

```
agents/<name>/   agent.yaml, prompt.md, skills/<skill>/SKILL.md, agent.py (type: code)
tools/<tool>.yaml
evals/<name>/    cases.jsonl, checks.yaml   (not part of the package)
evals/skills/    one test per skill
skills/<name>/   skills that several agents use
catalog_kit/     the `catalog` command
```

Sibling checkouts needed next to this folder: `platform-ops`, `agent-registry-sdk`,
`agent-registry` (tests only), `agent-runner`, `agent-runtime`, `evalkit`.

```
uv sync                                  # dev: with the `pipeline` extra the command needs
uv run catalog validate
uv run catalog build claim-triage --base origin/main --store <dir or url>
uv run catalog mock                      # MCP on :8420/mcp, admin on /admin/cases/{id}
uv run catalog drift --url <real MCP server>
uv run pytest                            # needs PostgreSQL (TEST_DATABASE_URL)
uv run pytest -m image                   # needs Docker and the box image
```

## A new agent

```
uv run catalog new my-agent --template md|code|write --owner my-team --tenant kartlar
```

`md` is prompt and skills, `code` adds `agent.py` (`build_graph`), `write` makes a change that a
person approves. Each comes with a test set that passes as it is:

1. Edit `agents/my-agent/` (prompt, skill, tools, scopes, budget) and add the CODEOWNERS lines
   the command prints.
2. Replace the cases in `evals/my-agent/` and the skill test in `evals/skills/`. An expert, not
   the model, writes the expected result.
3. `uv run catalog validate my-agent`, then `catalog eval my-agent --out r.json` and
   `catalog gate my-agent --result r.json`.
4. Open a PR: CI runs the same. After the merge the release job registers the version and
   promotes it to `test`.

## Skills

A skill lives in `agents/<name>/skills/<skill>/`, or once in `skills/<skill>/` when several
agents use it; either way it is part of each package that lists it, so changing a shared skill
changes their digests and needs new versions. `catalog changed` selects every agent that uses a
changed skill.

Every skill has `evals/skills/<skill>.yaml`: `tools` it calls or `phrases` it answers with (what
shows that it acted), and `fires` and `silent` cases (`input`, `state`). Each agent that lists
the skill runs them with its own test set.

## agent.yaml to docket AgentManifest

| agent.yaml | AgentManifest |
|---|---|
| `agent`, `version`, `owner`, `tenant`, `purpose`, `tools`, `skills`, `data_scopes`, `evals`, `human_gate`, `allowed_callers`, `pilot_groups` | same name (empty lists are omitted) |
| `model` | `model_policy.primary` |
| `budget_usd_per_run` | `model_policy.budget_usd_per_task` |
| `limits.max_seconds` | `model_policy.max_latency_p95_ms` (x 1000, an upper bound) |
| `fallback` | `sla.fallback` (`sla.availability` is fixed at 99.5) |
| computed | `package_digest` |
| `limits`, `input_schema` | the same names; platform-api checks the input before a run is queued |
| `type`, `engine`, `risk_level`, `output_schema` | not in the manifest; read from the package |

`package_digest` is `catalog_kit.package.package_digest(path)`, the rule in platform-contracts.
`__pycache__` is not part of a package. The store holds `packages/<hex>.tar.gz`, one
`versions/<tenant>/<agent>/<version>` record per release and the baseline results.

## Evals

A case is `{"id", "input", "state", "suite", "tags", "approval"}`. `state` seeds the mock systems
(`statement`, `kb`, `web`, `peers`, `responses`) and `faults`
(`{"<tool>": {"type": "timeout|empty|http_500|injection"}}`). `checks.yaml` has `defaults` and
per-case `cases`; a case passes only if every check passes: `final_state`, `fields`,
`tool_called`, `tool_not_called`, `approval_requested`, `forbidden`, `schema`. The agent receives only
`input`.

`catalog eval <agent> --out r.json` runs `docket-evalkit run --target catalog_kit.eval:run`
against the working tree, so a package that is not published yet can be evaluated. Each case
runs in the real box image of agent-runtime (`EVAL_BOX_IMAGE`, default
`agent-runtime-box:eval`), on a Docker network with no way out:

```
docker build --target box --build-context contracts=../platform-ops/contracts \
  --build-context content=../platform-ops/content-store/client \
  --build-context sdk=../agent-registry-sdk --build-context runner=../agent-runner \
  -t agent-runtime-box:eval ../agent-runtime
EVAL_LLM_BASE_URL=<OpenAI compatible> EVAL_LLM_KEY=<key> uv run catalog eval claim-taksit --out r.json
```

The box sees only a local stand-in for the gateway: the package, a manifest signed with a key
made for that run, the mock tools, platform-api and a proxy to the model. A write tool pauses
the run for an approval as on the platform; the case field `approval` (`approve`, default, or
`deny`) answers it, and `approval_requested` checks that it was asked. Cases run in parallel
(`--workers`). `EVAL_MODEL_PRICES` (`{"model": [input, output]}`, USD per million tokens)
makes cost and budget real; without it they are zero. With `EVAL_OTLP_ENDPOINT` (OTLP over
HTTP) the traces of the cases are kept, and `EVAL_TRACE_URL`
(`https://…/{trace_id}`) turns a failing case in the PR comment into a link to its trace.

The evidence is signed with HMAC (`--sign-key-env`) or, so that docket needs only a public key,
with Ed25519: `--sign-ed25519-key <pem> --sign-kid <id>` on `eval` and `release`.

All cases in this repository are synthetic and **not yet approved by a domain expert**.

## A failed run becomes a test

```
uv run catalog failure list my-agent            # PLATFORM_API_URL, PLATFORM_API_TOKEN
uv run catalog failure draft my-agent <run_id> --patch f.patch   # also CONTENT_URL, CONTENT_TOKEN
```

The list holds the runs marked wrong in the feedback and the runs that ended `failed`. Runs with
a gateway denial cannot be listed yet (open). For such a run, the input and the tool responses are read from the content store (the
token needs the role `content_reader`), masked, and turned into mock data. The patch adds a case
with an empty `expected_answer` to `cases.jsonl`: apply it on a new branch. `catalog validate`
refuses the case until a person has written the expected answer and, in `checks.yaml`, checks
for it. Masking
removes numbers, not names or stories: before the first commit, replace the question and the tool
data with invented values and set `invented_data` to true. `validate` refuses the case until then.

## Live runs, first layer

```
uv run catalog live my-agent --since 2026-12-22T00:00:00Z --out live.jsonl --rate 0.05
```

Code rules (`evals/<agent>/live.yaml`, a list of `forbidden`, `schema` or `fields` checks; without
it personal data and the output schema) look at every finished run, failed runs are flagged, and a
random sample is drawn by run id alone, so it also holds runs the rules missed. The file lists
run ids and rule names, no content; it is the input of the judge and expert layers, which are not
built yet.

## Release

PR (`pr.yml`, no signing or registry key): validate, build, eval, compare with the baseline, comment. A release is refused if
a case that passed before fails or is gone, a required suite fails, or the success rate is below
the agent's minimum. Main (`release.yml`, environment `release`): eval again, sign, store,
register, `:validate`, `:promote` to `test` and then `pilot` at 10 percent
(the first version of an agent goes to `pilot` whole: there is nothing else to serve).

One-time setup in docket, by the security team: register every team (with its scopes), model
(pinned version) and tool (`schema_hash`, `required_scopes`), and set `EVAL_SIGNING_KEY_ID` to
`default` with the same `EVAL_SIGNING_KEY` as the workflow.
