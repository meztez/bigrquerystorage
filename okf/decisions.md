---
title: "Decisions"
status: active
---

# Decisions — bigrquerystorage — R Interface to Google BigQuery Storage API

Durable architectural decisions extracted from the `bigrquerystorage` codebase, release history (`NEWS.md`), and issue/PR record. Never reuse or delete an accepted ID — mark superseded entries `Superseded by D-YY` and append a new `### D-YY:` entry.

Allowed status values: `Proposed`, `Needs Client Sign-Off`, `Accepted`, `Deferred`, `Superseded by D-YY`.

### D-01: Nanoarrow + Native C++17 Arrow IPC Fast Path (Dropping Heavy `arrow` Dependency)

- **Status:** Accepted
- **Date:** 2026-11-04
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`)
- **Context:** Early releases depended on the monolithic R `arrow` package (`#60`, `#64`), creating heavy install overhead and binary compatibility friction, while R-level row-by-row post-processing of nested `STRUCT`/`REPEATED` columns took minutes on moderate tables (`google_analytics_sample` took ~120 s in v1.2.3).
- **Decision:** Replace `arrow` with `nanoarrow (>= 0.6.0)` (`DESCRIPTION`, v1.2.0) and add a fused C++17 Arrow IPC encoder/decoder (`src/bqs_arrow_ipc.cpp`, `src/arrow_to_r.cpp`, `src/r_to_arrow.cpp`, v1.3.0 `#89`/`#90`) that converts uncompressed and ZSTD-compressed Arrow `RecordBatch`es directly to R vectors, derives type metadata from the `ReadSession` Arrow schema instead of calling `bigrquery::bq_table_fields()`, and post-processes nested `STRUCT`/`REPEATED` structures in C++. Retain `nanoarrow` as the zero-copy `type = "arrow"` (`nanoarrow_array_stream`) interface and fallback path (e.g., LZ4). `AVRO` output format is intentionally unsupported.
- **Consequences:** Minimal runtime dependency tree, 21x–47x faster downloads than BigQuery JSON REST (and ~50x faster on nested GA sessions), and seamless `type = c("tibble", "data.frame", "data.table", "arrow")` output selection.

### D-02: Pooled Multi-Stream gRPC Channels, Optional ZSTD Compression, and Interrupt-Safe Workers

- **Status:** Accepted
- **Date:** 2026-11-14
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`)
- **Context:** A single HTTP/2 gRPC channel and short 30-second client lifetime serialized network I/O and triggered repeated TLS handshakes on large downloads and uploads (`#85`, `#89`, `#90`, `#91`). Meanwhile, background C++ worker threads must never invoke the single-threaded R C API.
- **Decision:** `BigQueryReadClient` (`src/bqs_client.cpp`, `src/bqs_client.h`) pre-warms dedicated read (24) and write (12) gRPC channel/stub pools using `grpc.use_local_subchannel_pool=1`, 128 MB max receive/send message sizes, and retry/timeout policies from `inst/bqs_config/bigquerystorage_grpc_service_config.json`, cached in `.global$client` for 30 minutes (`1800s`). Multi-stream `ReadRows` (with optional `SplitReadStream` via `options(bigrquerystorage.split_streams = TRUE)`) and work-stealing `AppendRows` run on `std::thread` workers (`src/bqs_parallel.h`, `WorkerGroup`, default cap 16 via `options(bigrquerystorage.threads = n)`). The main R thread waits on a condition variable with 50 ms polling to check `Rcpp::checkUserInterrupt()`, cancel all registered `grpc::ClientContext`s on Ctrl-C or `n_max` saturation, and render `RProgress::RProgress`. When `libzstd` links at configure time (`-DHAVE_BQS_ZSTD`), `compression = "auto"` negotiates ZSTD Arrow buffer compression.
- **Consequences:** High multi-stream throughput on both reads and writes, clean cancellation without crashing R, and strict isolation of all `SEXP` allocations to the main R thread.

### D-03: Native `BigQueryWrite` Storage Write API with `AUTO` / `PENDING` / `DEFAULT` Streams & Strict Type Validation

- **Status:** Accepted
- **Date:** 2026-11-25
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`)
- **Context:** Users and upstream `bigrquery::bq_table_upload(..., api = "arrow")` required fast Arrow uploads (`#40`, `#91`), while silent coercion of incompatible R columns (e.g., character into `INT64`) risked uploading `NULL`s without error (`#96`).
- **Decision:** Implement `bqs_table_upload()` (`R/bqs_upload.R`, `src/bqs_write.cpp`) over `BigQueryWrite::AppendRows` using Arrow `RecordBatch` payloads sliced to stay below the 20 MB `AppendRows` gRPC request cap (`maxRequestMessageBytes = 20971520`). Default `stream_type = "AUTO"` uses parallel `_default` streams with `on.exit()` table cleanup on failure when creating a brand-new table, and atomic `PENDING` streams (`CreateWriteStream` -> `AppendRows` -> `FinalizeWriteStream` -> `BatchCommitWriteStreams`) when modifying existing tables, retrying transient `NOT_FOUND` after DDL table recreation (`524221e`). Enforce strict pre-upload type validation (`#96`, `#97`) in `bqs_col_to_arrow_array()` and `r_to_arrow.cpp`: reject incompatible R types, fractional/`NaN`/`Inf`/out-of-range doubles into `INT64`, and unparseable strings into temporal/decimal columns before sending any RPCs, while preserving lossless whole-number `double` -> `INT64` and all-`NA` `logical` conversions.
- **Consequences:** 10x–20x upload speedup over BigQuery JSON load jobs, atomic commits on existing tables, and fail-fast schema safety.

### D-04: Credential Recycling from `bigrquery` with Google ADC Fallback

- **Status:** Accepted
- **Date:** 2024-11-03
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`)
- **Context:** Implementing an independent OAuth/gargle browser login flow inside a C++ gRPC package duplicates `bigrquery` and caused auth drift across user accounts and `gcloud` application-default setups (`#73`, `#78`).
- **Decision:** `bqs_auth()` (`R/bqs_download.R`) first checks `bigrquery::bq_has_token()` and extracts the active OAuth refresh token (formatted as `authorized_user` JSON for `grpc::GoogleRefreshTokenCredentials`) or bearer access token (`grpc::AccessTokenCredentials`) from `bigrquery`'s internal `.auth$cred`. If no `bigrquery` token is active, `bqs_client()` falls back to `grpc::GoogleDefaultCredentials()` (ADC via `GOOGLE_APPLICATION_CREDENTIALS`, `gcloud auth application-default login`, or GCP metadata server). On Windows, `.onLoad()` sets `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` from bundled `inst/roots.pem` when unset.
- **Consequences:** Zero extra login prompts when used with `bigrquery` or on GCP workloads; callers who switch `bigrquery` credentials mid-session must invoke `bqs_deauth()` to invalidate the 30-minute cached gRPC client.

### D-05: Lossless `INT64` Pipeline & Owned Storage for Borrowed Arrow ALTREP Strings

- **Status:** Accepted
- **Date:** 2026-11-25
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`) / Hadley Wickham (`#94`) / Bill Evans (`#87`)
- **Context:** Converting BigQuery `INT64` through R `double` silently rounded integers above $2^{53}$ (`#86`, `r-dbi/bigrquery#689`); `nanoarrow <= 0.9.0` ignored list offsets for `REPEATED INT64` inside `RECORD`s; and single-batch fallback columns (such as `STRUCT` containing string fields) suffered a use-after-free when `nanoarrow`'s lazy ALTREP string vectors outlived `DecodedBatch` buffers (`#94`).
- **Decision:** Always decode Arrow `int64` via `bit64::integer64` (rebuilding nested `REPEATED` `INT64` directly from Arrow offset/value buffers in `src/arrow_to_r.cpp`) before applying `bigint = c("integer", "integer64", "numeric", "character")`, reporting integer-overflow warnings once per column/nested conversion. For borrowed Arrow arrays in `src/bqs_arrow_ipc.cpp`, store `std::shared_ptr<DecodedBatchStorage>` inside `BorrowedArrayPriv` and deep-copy `ArrowSchema` (`deep_copy_arrow_schema()`) so `nanoarrow` ALTREP string vectors keep backing memory alive across garbage collection without eager string copying.
- **Consequences:** Full 64-bit integer fidelity across flat, `STRUCT`, and `REPEATED` columns and GC-safe ALTREP string columns returned from `bqs_download_direct()`.

### D-06: Anticonf Cross-Platform Build, Install-Time Protobuf Codegen & CRAN Portability

- **Status:** Accepted
- **Date:** 2026-11-12
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`) / Jeroen Ooms / Gábor Csárdi
- **Context:** Shipping pre-generated `.pb.cc`/`.pb.h` files breaks across system `libprotobuf`/`libgrpc++` versions (`#28`, `#34`, `#74`, `#80`). CRAN additionally rejects `Rf_error()` in C++ destructors (`#84`), `#pragma` warnings, missing `CXX_STD = CXX17` on R < 4.3 (`a5cf848`), unaligned `__int128` loads on Windows (`fcf12cf`), and gRPC >= 1.66 logging API changes (`#75`).
- **Decision:** Bundle canonical `.proto` specs under `src/protos/` (refreshed via `scripts/protos.R`) and compile them at install time using `protoc` + `grpc_cpp_plugin` in the Anticonf `configure` script (Unix/macOS: `pkg-config`, `INCLUDE_DIR`/`LIB_DIR`, Homebrew, or `autobrew` static gRPC) and `configure.win` (selecting `src/Makevars.win.withgrpc` on R >= 4.3 / Rtools43+ or `src/Makevars.win.withoutgrpc` + `tools/winlibs.R` on R 4.1–4.2). Require `CXX_STD = CXX17`, probe `libzstd` via compile-and-link test (`-DHAVE_BQS_ZSTD`), sanitize generated protobuf headers (`PROTOBUF_DEPRECATED`, `#pragma`, `OPTION` -> `OPTIONFIX`), dispatch logging between `absl::LogSink` (gRPC >= 1.66) and `gpr_set_log_function`, use `Rcpp::stop()` in `RProgress.h`, and read 128-bit/multi-byte values via `bqs_ipc::load_unaligned<T>()` (`std::memcpy`).
- **Consequences:** Reproducible builds across Debian, Ubuntu, Fedora, Rocky, Alpine (`tools/build/linux/`), macOS (Intel & ARM64), and Windows (R 4.1+ / Rtools43+ / ARM64) with clean `R CMD check --as-cran`.

### D-07: Lean 4-Export Public Surface (DBI Methods & Runtime Monkey-Patching Removed)

- **Status:** Accepted
- **Date:** 2024-09-30
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`) / Hadley Wickham (`#61`)
- **Context:** Pre-1.2 releases exposed experimental DBI methods (`dbi.R`, `#50`, `#52`) and `overload_bq_table_download()` using `rlang::env_unlock()` (`#57`, `#61`), which duplicated `bigrquery` and broke under upcoming `rlang` deprecations.
- **Decision:** Remove DBI methods and runtime namespace patching. Keep `bigrquerystorage` focused strictly on 4 exported functions (`bqs_table_download()`, `bqs_table_upload()`, `bqs_auth()`, `bqs_deauth()`) and let upstream `bigrquery` delegate explicitly to `bigrquerystorage` when `api = "arrow"`.
- **Consequences:** Stable, minimal `NAMESPACE` contract, zero namespace-unlocking hacks, and clear boundary between `bigrquery` (SQL/REST/DBI orchestration) and `bigrquerystorage` (Arrow gRPC data plane).

### D-08: Lazy gRPC Channel Creation & Shared Default SSL Root Store (`#98`)

- **Status:** Accepted
- **Date:** 2026-12-31
- **Owner / Sign-Off:** Bruno Tremblay (`meztez`) (amends `D-02` channel pre-warming)
- **Context:** In v1.3.1, `BigQueryReadClient` unconditionally created and called `GetState(true)` on 24 read + 12 write channels in its constructor, and `bqs_auth()` passed `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` contents as `pem_root_certs` (causing every channel to re-parse the full CA bundle on background threads). On R exit, background `SSL_CTX_new_ex` work raced OpenSSL's `OPENSSL_cleanup()`, causing intermittent status 139 segfaults (`#98`).
- **Decision:** Create only 1 lazy read channel (`warm_connect = false`) and 0 write channels in `BigQueryReadClient`, default `EnsureChannels()`/`EnsureWriteChannels()` to `warm_connect = false` across read/write entrypoints, remove the speculative pre-DDL `bqs_warm_write_channels()` call in `bqs_table_upload()`, enable `finalizeOnExit = true` on the `BigQueryReadClient` `Rcpp::XPtr`, and pass `root_certificate = ""` from `bqs_auth()` on initial/unchanged auth so gRPC reads `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` once into its shared default root store (leaving the internal `bqs_client(..., root_certificate = )` parameter intact for explicit overrides). Track the initial env var value in `.global$default_ssl_roots` (not cleared by `bqs_deauth()`) and pass the new path explicitly as `root_certificate` if `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` changes mid-session to a different non-empty value. Do not call deprecated `grpc_shutdown_blocking()`, since `grpcpp` owns the global `grpc_init()` refcount.
- **Consequences:** Eliminates speculative background TLS setup and repeated PEM bundle parsing at client creation/exit while preserving mid-session `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` reloads after `bqs_deauth()` + `bqs_auth()` (eliminating the cached-default-store tradeoff).
