# Copilot Instructions — bigrquerystorage — R Interface to Google BigQuery Storage API

Treat [AGENTS.md](../AGENTS.md) as the single source of truth for repository architecture, invariants, and workflow rules.
Read [okf/index.md](../okf/index.md) before modifying non-trivial code; do not duplicate rules into this file.

## Quick Verification

```bash
Rscript -e "devtools::test()"
R CMD build . && R CMD check --no-manual *.tar.gz && rm -rf *.tar.gz *.Rcheck
python3 scripts/check-okf.py
```
