---
okf_version: "0.3"
title: "bigrquerystorage — R Interface to Google BigQuery Storage API"
description: "Canonical knowledge map, architecture overview, type invariants, and starter prompt for bigrquerystorage (R + C++17 gRPC/Arrow client)."
---

# bigrquerystorage — R Interface to Google BigQuery Storage API

`bigrquerystorage` (`meztez/bigrquerystorage`, v1.3.1, Apache-2.0, `R >= 4.1`) is a CRAN R + C++17 package wrapping Google's BigQuery Storage v1 gRPC APIs (`BigQueryRead` and `BigQueryWrite`) with native Apache Arrow `RecordBatch` streaming and `nanoarrow (>= 0.6.0)` integration. It serves both as the Arrow transfer backend for `bigrquery` (`api = "arrow"`) and as a direct client declaring **4 exported functions** in `NAMESPACE`: `bqs_table_download()`, `bqs_table_upload()`, `bqs_auth()`, and `bqs_deauth()`.

## Knowledge Map

| Document | Purpose |
| --- | --- |
| [decisions.md](decisions.md) | Architectural decisions (`D-01`–`D-07`): Arrow/nanoarrow fast path, gRPC channel pools, Storage Write API, auth, `INT64`/ALTREP safety, cross-platform CRAN build, and lean API boundary |
| [playbook.md](playbook.md) | System toolchain prerequisites, configure/build/test/CRAN check commands, proto refresh, Docker matrix, runtime options, and credential/secret handling |

- Agent & contributor instructions: [AGENTS.md](../AGENTS.md)

## System Architecture

| Layer | Key Files | Responsibilities |
| --- | --- | --- |
| Public R API & Schema | `R/bqs_download.R`, `R/bqs_upload.R`, `R/bqs_schema.R`, `R/bigrquerystorage.R` | 4 exported functions, `bigrquery` credential recycling, destination DDL (`create_disposition`/`write_disposition`), schema inference, and strict upload type validation |
| C++17 gRPC Transport | `src/bqs_client.h`, `src/bqs_client.cpp`, `src/bqs_read.cpp`, `src/bqs_write.cpp`, `src/bqs_parallel.h` | Read/write gRPC channel pools (128 MB max msg, 30-min reuse), parallel `ReadRows`/`SplitReadStream`, work-stealing `AppendRows` (`PENDING`/`DEFAULT`), interrupt-safe worker progress |
| Arrow IPC & Type Conversion | `src/bqs_arrow_ipc.h`, `src/bqs_arrow_ipc.cpp`, `src/arrow_to_r.cpp`, `src/r_to_arrow.cpp` | Direct Arrow IPC encode/decode with optional `libzstd` (`-DHAVE_BQS_ZSTD`), lossless `INT64`/`Decimal128`/`Decimal256`, C++ nested `STRUCT`/`REPEATED` post-processing, owned ALTREP buffers |
| Protobuf & Build System | `src/protos/`, `configure`, `configure.win`, `src/Makevars.in`, `src/Makevars.win.*`, `tools/winlibs.R`, `cleanup` | At-configure `protoc` + `grpc_cpp_plugin` codegen, `libzstd` probe, macOS Homebrew/`autobrew` fallback, Windows Rtools43+ / R 4.1–4.2 winlibs switch |
| Runtime Config & Tests | `inst/bqs_config/bigquerystorage_grpc_service_config.json`, `tests/testthat/`, `tools/build/linux/` | gRPC method timeouts/retries (20 MB `AppendRows` limit), offline unit tests (`test-bigint.R`, `test-convert.R`), gated live GCP integration suite (`test-integration.R`), 12-distro Dockerfiles |

## BigQuery <-> Arrow <-> R Type Contract

| BigQuery SQL Type | Arrow / Extension Representation | R Representation (`bqs_table_download` / `bqs_table_upload`) |
| --- | --- | --- |
| `INT64` | `int64` (`l`) | Read via `bit64::integer64`, then mapped per `bigint` (`"integer"`, `"integer64"`, `"numeric"`, `"character"`); upload accepts `integer`, `integer64`, lossless whole-number `double`, or all-`NA` `logical` |
| `FLOAT64`, `BOOL`, `STRING`, `JSON` | `double`, `bool`, `utf8` | `double` (preserving `NaN` vs `NA_real_`), `logical`, UTF-8 `character` (`factor` uploaded as `STRING`) |
| `NUMERIC` / `BIGNUMERIC` | `Decimal128(38, 9)` / `Decimal256(76, 9\|38)` | C++ direct conversion to `double` on read; strict C++ limb parser for numeric/character on upload |
| `DATE`, `TIME`, `DATETIME`, `TIMESTAMP` | `date32`, `time64[us]`, `timestamp[us]` (UTC / `google:sqlType:datetime`) | `Date`, `hms::hms`, `POSIXct` (`tz = "UTC"`); strict ISO string parsing on upload |
| `BYTES`, `GEOGRAPHY`, `RANGE` | `binary`, `utf8` (`google:sqlType:geography`), `struct<start, end>` | `blob::blob`, `wk::wkt`, 2-column `start`/`end` data frame |
| `STRUCT` / `RECORD`, `REPEATED` | `struct`, `list` / `large_list` | Nested `tibble` / `data.frame` and list-columns (C++ post-processed; `REPEATED INT64` lossless) |

## Starter Prompt

```text
You are working on bigrquerystorage (meztez/bigrquerystorage) — a CRAN R + C++17 gRPC/Apache Arrow interface to Google's BigQuery Storage Read and Write APIs. Before proposing or making changes:
1. Read in order: `AGENTS.md`, `okf/index.md`, `okf/decisions.md`, `okf/playbook.md`.
2. Respect all Hard Invariants in `AGENTS.md` and accepted `D-01`–`D-07` decisions: preserve the 4-export `NAMESPACE` (`bqs_table_download`, `bqs_table_upload`, `bqs_auth`, `bqs_deauth`), keep C++ worker threads free of R API calls, preserve ALTREP `DecodedBatchStorage` shared ownership (#94) and strict upload type validation (#96), and maintain CRAN portability across Linux, macOS, and Windows.
3. Never modify, stage, or commit credentials (`auth.json`, `GCP_SERVICE_ACCOUNT`), pre-existing CRAN submission notes (`CRAN-SUBMISSION`, `cran-comments.md`) unless requested, or generated build outputs (`src/google/`, `src/Makevars`, `*.o`, `*.so`).
4. Verify changes with offline unit tests (`Rscript -e "testthat::test_local(filter = 'bigint|convert')"`), `R CMD build && R CMD check --no-manual`, and `python3 scripts/check-okf.py` before finishing.

Task: <describe your task here>
```
