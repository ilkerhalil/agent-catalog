# agent-catalog (stage 1)

Sürümlü agent paketleri: `agents/claim-triage/{manifest.yaml,prompt.md,skills/,references/,evals/cases.yaml}`.

- `agent_catalog.package.load_package(agents_dir, agent)` manifesti doğrular, prompt/skill/referans dosyalarını okur ve `package_digest` (manifest+prompt+skills+references) ile `evals_digest` (test seti) üretir.
- Bir cümle değişince paket özeti değişir; çalışma kaydı bu özeti taşır.
- CLI: `python -m agent_catalog.cli check`, `digest --agent claim-triage`, `export-evals --agent claim-triage --out cases.jsonl` (docket-evalkit JSONL), `docket-manifest --agent claim-triage --tenant denizbank` (docket AgentManifest).
- Eval target: `agent_catalog.eval_target:run` runs a case through the live platform-api (used by `docket-evalkit run --target agent_catalog.eval_target:run`).
- `CODEOWNERS` ile klasör sahipliği; yeni araçlar kapalı doğar.
- Test: `.venv/bin/pytest agent-catalog/tests -q`.
