# GEX Key Levels

Use Python 3.11+ with native Tcl/Tk. Install development dependencies with `python -m pip install -r requirements-dev.txt`. Run commands through RTK when available.

| Read on demand | Covers |
| --- | --- |
| [README](README.md) | Startup, data semantics, export, updates |
| [Defaults](config.example.json) | Watchlist, provider, analysis, refresh settings |
| [CI](.github/workflows/tests.yml) | macOS and Windows release checks |
| [Providers](gex/providers/AGENTS.md) | Pacing, expiry coverage and fallback |
| [Probabilities](PROBABILITY.md) | Forecast definitions, validation, local history and replay |
| [Benchmarks](benchmarks/README.md) | Offline Mac workload, timings and memory |

- Define an observable acceptance condition, then deliver the shortest production change. Reserve design work for consequential choices. Simplify one element at a time and keep removals only when quality and behavior hold. Treat 100× faster delivery as a goal. Measure before claiming a speedup.
- Trace callers and extend the existing owner while preserving inputs, failures and caller contracts. Prefer indexed CodeGraph for relationships, `rg` for literals and direct reads for known files. Read only relevant docs and keep area-specific rules beside the code.
- Start with `python -m gex --provider demo --no-cnn` or add `--check SPY --all` for CLI output. Use a temporary config for preference changes. Explain any gap requiring a narrower test.
- Preserve the failing case for each bug and generalize it into a deterministic property over meaningful inputs or action sequences. Cite coverage that already proves it.
- Trace validation, state, persistence, retries and concurrency. State the domain, assumptions and observable result. Seek a proof tied to the code or the smallest counterexample. Turn defects into regressions and report bounded checks and unresolved claims separately.
- Run focused checks, then `ty check --error-on-warning gex tests` and `python -m pytest -q` with a working Tk window. Keep all six locale catalogs and placeholders in sync.
