---
title: "Playbook"
status: active
---

# Playbook — bigrquerystorage — R Interface to Google BigQuery Storage API

## Prerequisites

- **R:** `>= 4.1` with a **C++17** compiler toolchain.
- **System libraries (source builds):** `libgrpc++`, `libprotobuf`, `protoc`, `grpc_cpp_plugin`, `pkg-config` (or `pkgconf`), and optionally `libzstd` (recommended for ZSTD Arrow IPC compression) and `liblz4`:
  - **Debian 11–12 / Ubuntu 22.04–24.04:** `sudo apt-get install -y libgrpc++-dev libprotobuf-dev protobuf-compiler-grpc libzstd-dev liblz4-dev pkg-config`
  - **Fedora 40–41 / Rocky Linux 9:** `sudo dnf install -y grpc-devel grpc-plugins protobuf-devel libzstd-devel pkgconf`
  - **Alpine 3.19–Edge:** `apk add grpc-dev protobuf-dev re2-dev c-ares-dev zstd-dev`
  - **macOS:** `brew install grpc zstd lz4 pkg-config` (if Homebrew is absent, `configure` downloads static pre-built `grpc` via `autobrew`).
  - **Windows:** `Rtools43+` for R `>= 4.3` (includes `grpc`, `protobuf`, `zstd`); on R `4.1–4.2`, `configure.win` invokes `tools/winlibs.R` to fetch static bundles.
- **R packages:** `nanoarrow (>= 0.6.0)`, `Rcpp`, `rlang`, `assertthat`, `lifecycle`, `bit64`, `tibble`; suggested/dev: `bigrquery`, `testthat`, `devtools`, `roxygen2`, `blob`, `hms`, `wk (>= 0.3.2)`, `tzdb`, `base64enc`, `data.table`.
- **Python:** `3.11+` (stdlib-only) for `scripts/check-okf.py` and `scripts/okf_checks.d/r_namespace_parity.py`.

## Build, Test & CRAN Check

```bash
# 1. OKF v0.3 hygiene & NAMESPACE export parity check (4 exported functions)
python3 scripts/check-okf.py

# 2. Local source build & install (runs ./configure, compiles protos into src/google/, probes libzstd)
R CMD INSTALL .
# Custom prefix fallback when pkg-config is unavailable:
# R CMD INSTALL --configure-vars='INCLUDE_DIR=/usr/local/include LIB_DIR=/usr/local/lib' .

# 3. Fast offline unit tests (no GCP credentials needed: INT64, Decimal128/256, ALTREP, upload validation)
Rscript -e "testthat::test_local(filter = 'bigint|convert')"

# 4. Full test suite (runs live BigQuery integration tests when env vars below are set)
Rscript -e "devtools::test()"

# 5. CRAN tarball build & check (clean up tarball and *.Rcheck afterward)
R CMD build . && R CMD check --no-manual bigrquerystorage_*.tar.gz && rm -rf bigrquerystorage_*.tar.gz bigrquerystorage.Rcheck

# 6. Strict CRAN pre-submission check
R CMD build . && R CMD check --as-cran bigrquerystorage_*.tar.gz && rm -rf bigrquerystorage_*.tar.gz bigrquerystorage.Rcheck
```

### Regenerating Generated Files & Updating Protos

```bash
# After changing [[Rcpp::export]] C++ functions or roxygen2 comments:
Rscript -e "Rcpp::compileAttributes()"
Rscript -e "roxygen2::roxygenise()"

# Refresh Google BigQuery Storage v1 .proto files under src/protos/ from googleapis:
Rscript scripts/protos.R
# Verify PROTO_FILES in configure, src/Makevars.in, src/Makevars.win.withgrpc, and src/Makevars.win.withoutgrpc match.

# Remove local configure/build outputs (src/Makevars, src/Makevars.win, configure.log, .deps):
./cleanup
```

### Multi-Distro Linux Container Smoke Tests

Dockerfiles for 12 supported Linux distributions live under `tools/build/linux/` (run manually via `.github/workflows/linux.yaml` or locally):

```bash
docker build -f tools/build/linux/Dockerfile-ubuntu-24.04 -t bqs:ubuntu-24.04 .
docker run --rm bqs:ubuntu-24.04 R -q -e 'library(bigrquerystorage)'
```

### Runtime Options & Diagnostics

- `options(bigrquerystorage.threads = 8L)` — overrides worker concurrency for parallel download/decode and upload (defaults to hardware cores capped at 16).
- `options(bigrquerystorage.split_streams = TRUE)` — controls dynamic `SplitReadStream` balancing during direct downloads.
- `options(bigquerystorage.project = "<project-id>")` — default billing `parent` project for `bqs_table_download()`.
- `bigrquerystorage:::bqs_set_log_verbosity(0)` — enables verbose gRPC/absl diagnostics (`0` = info, `1` = warning, `2` = error default).
- Call `bqs_deauth()` whenever switching `bigrquery` credentials in an active R session so the 30-minute cached gRPC client is recreated.

### Building the Static OKF Viewer Locally

```bash
uvx --from git+https://github.com/Boostao/blueprint blueprint viewer . --output site/okf
```

GitHub Pages publishing is automated by `.github/workflows/blueprint-pages.yml`, deploying the static viewer to `{root}/blueprint/` (`https://meztez.github.io/bigrquerystorage/blueprint/`) once repository Pages source is set to **GitHub Actions**.

## Access, Secrets & Integration Tests

`tests/testthat.R` gates live BigQuery integration tests (`tests/testthat/test-integration.R`) on both `BIGQUERY_TEST_PROJECT` and `GCP_SERVICE_ACCOUNT` being non-empty. **Never commit raw credentials, service account JSON files (`auth.json`), or personal workstation paths.**

| Resource | Owner / System | Access / Retrieval Method | Notes |
| --- | --- | --- | --- |
| `BIGQUERY_TEST_PROJECT` | GitHub Actions secret / local env | GCP billing project ID for BigQuery Storage Read & Write integration tests | Used by `bigrquery::bq_test_project()` and `tests/testthat.R` gate |
| `GCP_SERVICE_ACCOUNT` | GitHub Actions secret / local env | Base64-encoded GCP service account JSON with BigQuery Data Editor + Read Session User roles | Decoded to a temp file by `auth_fn()` in `tests/testthat/test-integration.R` |
| `GOOGLE_APPLICATION_CREDENTIALS` | Local dev / GCP runtime ADC | Path to local service account JSON or `gcloud auth application-default login` | Local `auth.json` is gitignored and `.Rbuildignore`d; never stage or commit it |
| `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` | Optional runtime env var | Path to PEM root CA bundle | Auto-set on Windows by `.onLoad()` from bundled `inst/roots.pem` |
| CRAN & GitHub repository admin | Maintainer (`meztez`) | CRAN submission portal (`CRAN-SUBMISSION`, `cran-comments.md`) and GitHub repo settings | Keep `CRAN-SUBMISSION` and `cran-comments.md` excluded via `.Rbuildignore` |

## CI Workflows

- `.github/workflows/R-CMD-check.yaml` — Multi-OS CRAN check matrix (macOS release + Homebrew, Windows release/devel, Ubuntu devel/release/oldrel-1..4) with live BigQuery integration tests on repo secrets.
- `.github/workflows/linux.yaml` — `workflow_dispatch` Docker build + package load verification across Alpine 3.19–Edge, Debian 11/12/unstable, Fedora 40/41, Rocky 9, and Ubuntu 22.04/24.04.
- `.github/workflows/pr-commands.yaml` — Maintainer `/document` (`roxygen2::roxygenise()`) and `/style` (`styler::style_pkg()`) PR comment commands.
- `.github/workflows/okf-hygiene.yml` — Runs `python3 scripts/check-okf.py --github-annotations` on push/PR.
- `.github/workflows/blueprint-pages.yml` — Builds and publishes the static OKF v0.3 HTML viewer to `{root}/blueprint/` via GitHub Actions Pages.

## Repository Conventions

- Follow [AGENTS.md](../AGENTS.md) for hard invariants, C++ thread/memory rules, and CRAN stack guardrails.
- Record durable architecture, API, or build-system decisions in [decisions.md](decisions.md).
- Keep `README.md` synchronized by editing `README.Rmd` (and benchmark outputs in `scripts/benchmark_bigrquerystorage.R`).
