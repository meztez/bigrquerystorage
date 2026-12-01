# AGENTS.md — bigrquerystorage — R Interface to Google BigQuery Storage API

## Purpose

`bigrquerystorage` (`meztez/bigrquerystorage`, Apache-2.0, CRAN R package) is an R + C++17 gRPC/Apache Arrow client for Google's BigQuery Storage API, implementing both `BigQueryRead` (`bqs_table_download()`) and `BigQueryWrite` (`bqs_table_upload()`). It powers high-throughput Arrow transfers for `bigrquery::bq_table_download(..., api = "arrow")` and `bigrquery::bq_table_upload(..., api = "arrow")` as well as direct R callers via **4 exported functions** (`bqs_table_download()`, `bqs_table_upload()`, `bqs_auth()`, `bqs_deauth()`).

- **R layer (`R/`):** Public API wrappers, `bigrquery` credential recycling, BigQuery table DDL/disposition helpers, schema inference/normalization, and strict pre-upload type validation (`R/bigrquerystorage.R`, `R/bqs_download.R`, `R/bqs_schema.R`, `R/bqs_upload.R`, plus generated `R/RcppExports.R`).
- **C++17 core (`src/`):** Pooled gRPC read/write channels (`bqs_client.*`), multi-stream `ReadRows` & `SplitReadStream` (`bqs_read.cpp`), work-stealing `AppendRows` + `PENDING`/`DEFAULT` stream commit (`bqs_write.cpp`), custom Arrow IPC encoder/decoder + optional `libzstd` (`bqs_arrow_ipc.*`), fused Arrow <-> R converters (`arrow_to_r.cpp`, `r_to_arrow.cpp`), thread-pool helpers (`bqs_parallel.h`), and generated protobuf/gRPC sources compiled at install time from `src/protos/`.
- **Build & CRAN packaging:** Unix/macOS Anticonf (`configure`, `src/Makevars.in`, `cleanup`), Windows toolchain switcher (`configure.win`, `src/Makevars.win.withgrpc`, `src/Makevars.win.withoutgrpc`, `tools/winlibs.R`), gRPC service retry config (`inst/bqs_config/bigquerystorage_grpc_service_config.json`), and multi-distro Linux Docker build tests (`tools/build/linux/`).

## Knowledge Routing

Read [okf/index.md](okf/index.md) first, then follow the relevant document below:

<!-- blueprint:routing:start -->
| Need | Canonical Document |
| --- | --- |
| Knowledge map & starter prompt | [okf/index.md](okf/index.md) |
| Decisions (`D-XX`) & sign-offs | [okf/decisions.md](okf/decisions.md) |
| Setup, run, test & access handoff | [okf/playbook.md](okf/playbook.md) |
<!-- blueprint:routing:end -->

- OKF curation & wave-boundary protocol: [.agents/skills/okf-curator/SKILL.md](.agents/skills/okf-curator/SKILL.md)
- Local workstation paths & sibling repos: optional gitignored `.agents.local.md` (never commit personal home paths)

## Hard Invariants

- **In-place truth:** Update living docs under `okf/` in place when contracts or architecture change; use wave-boundary curation during parallel agent worktree runs.
- **Zero stray markdown:** Keep active docs inside `okf/` and historical snapshots under `archive/` (or `okf/history/`).
- **Zero secrets or personal paths:** Never commit `auth.json`, `.env` files, GCP service account keys, `GCP_SERVICE_ACCOUNT` tokens, or workstation home paths.
- **Single agent source of truth:** Keep `CLAUDE.md` (`@AGENTS.md`) and `.github/copilot-instructions.md` as thin pointers to this file.
- **Stable 4-export `NAMESPACE` & `bigrquery` contract:** Preserve backward compatibility for `bqs_table_download()`, `bqs_table_upload()`, `bqs_auth()`, and `bqs_deauth()`, including `bigrquery::bq_table` inputs and `create_disposition`/`write_disposition` semantics used by `bigrquery` (`api = "arrow"`). Do not reintroduce DBI methods or `rlang::env_unlock()` monkey-patching.
- **Lossless type conversion & strict upload validation:** Never coerce `INT64` (scalar, `STRUCT`, or `REPEATED`) through R `double` before applying `bigint`; fail loudly on incompatible upload column types or unparseable values rather than silently writing `NULL`.
- **C++ memory, alignment & R thread-safety:** Never call R C API or allocate `SEXP`s from background `std::thread` workers — poll `Rcpp::checkUserInterrupt()` only on the main R thread. Keep `BorrowedArrayPriv`'s `std::shared_ptr<DecodedBatchStorage>` ownership and deep-copied `ArrowSchema` intact so `nanoarrow` ALTREP strings remain valid after `bqs_download_direct()` returns. Use `bqs_ipc::load_unaligned<T>()` (`std::memcpy`) instead of unaligned `__int128` loads, and use `Rcpp::stop()` (never raw `Rf_error()`) in C++ code.
- **CRAN-clean generated artifacts:** Never commit generated `src/google/*.pb.*`, `src/Makevars`, `src/Makevars.win`, `inst/roots.pem`, `*.o`, or `*.so`. Whenever `[[Rcpp::export]]` signatures or roxygen tags change, regenerate via `Rcpp::compileAttributes()` and `roxygen2::roxygenise()`.

## Stack Guardrails

<!-- blueprint:traits:start -->
- **R Package / CRAN Hygiene (`r-pkg`):** Never hand-edit generated `NAMESPACE` or `man/*.Rd` files — update roxygen2 tags and regenerate with `roxygen2::roxygenise()`. Keep Blueprint and OKF paths listed in `.Rbuildignore` so `R CMD check --as-cran` stays clean, and keep `NAMESPACE` export counts documented in `okf/` synchronized with actual exports.
<!-- blueprint:traits:end -->

## Validation

```bash
# Fast offline unit tests (no GCP credentials required)
Rscript -e "testthat::test_local(filter = 'bigint|convert')"
# Regenerate Rcpp/roxygen artifacts when C++ exports or docs change
Rscript -e "Rcpp::compileAttributes(); roxygen2::roxygenise()"
```

<!-- blueprint:validation:start -->
```bash
python3 scripts/check-okf.py
Rscript -e "devtools::test()"
R CMD build . && R CMD check --no-manual *.tar.gz && rm -rf *.tar.gz *.Rcheck
```
<!-- blueprint:validation:end -->
