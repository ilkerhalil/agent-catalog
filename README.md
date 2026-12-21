# agent-catalog

Sürümlü agent paketleri: `agents/{claim-triage,claim-taksit,claim-coordinator}/...`.

- `agent_catalog.package.load_package(agents_dir, agent)` manifesti doğrular, prompt/skill/referans dosyalarını okur ve `package_digest` (manifest+prompt+skills+references) ile `evals_digest` (test seti) üretir.
- Bir cümle değişince paket özeti değişir; çalışma kaydı bu özeti taşır.
- CLI: `python -m agent_catalog.cli check`, `digest --agent claim-triage`, `export-evals --agent claim-triage --out cases.jsonl` (docket-evalkit JSONL), `docket-manifest --agent claim-triage --tenant denizbank` (docket AgentManifest).
- AgentTeam geçişi: `import-agentteam --out export.json`; `migrate-poll --inbox DIR --ledger FILE [--watch]` (idempotent sha256 poller, bundle desteği, hata satırları), `migrate-dashboard --ledger FILE --out dash.html` (kaçışlı HTML).
- Akış: pakete opsiyonel `flow.yaml` (`name`, `start`, `max_steps`, `steps: id/agent/input/on_success/on_failure` veya `parallel: [{id, agent, input}]`); `package_digest`'e dahildir; `check` tüm akışları doğrular (bilinmeyen adım/ajan, döngü, max_steps, yinelenen/karışık paralel id'leri, sahip takım uyuşmazlığı). Örnekler: `agents/claim-triage/flow.yaml` (`claim-flow`, sıralı) ve `agents/claim-coordinator/flow.yaml` (`claim-parallel-flow`, 2 paralel dal + merge).
- Karşılaştırma: `agent_catalog.benchmark.compare_results` / `load_baseline`; kök `scripts/compare_agentteam.py` gerçek AgentTeam baseline export'u ile aynı vakaları kıyaslar.
- Eval target: `agent_catalog.eval_target:run` runs a case through the live platform-api (used by `docket-evalkit run --target agent_catalog.eval_target:run`).
- `CODEOWNERS` ile klasör sahipliği; yeni araçlar kapalı doğar.
- Test: `.venv/bin/pytest agent-catalog/tests -q` (8 test).
