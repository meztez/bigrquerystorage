## Patch release note (`1.3.2`)

This is a patch release (`1.3.2`) addressing an intermittent R-exit segfault
introduced in `1.3.0`/`1.3.1` and a minor `configure` cleanup:

* Fix an intermittent segfault at R exit after `bqs_table_download()` (#98) by
  creating gRPC read and write channels lazily without speculative
  `GetState(true)` warm-up, delegating `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` to
  gRPC's shared default root store on initial/unchanged auth (with explicit
  fallback if the env var changes mid-session), and enabling `finalizeOnExit`
  on the cached `BigQueryReadClient` external pointer.
* Restrict `configure`'s `PROTOBUF_DEPRECATED` `sed` pass to generated
  `.pb.cc`/`.pb.h` files and remove temporary `*.pb.*.bak` files.

## Test environments

* Local Fedora Linux 45 (x86_64), R 4.6.2 (GCC 16.2)
* GitHub Actions (`https://github.com/meztez/bigrquerystorage/actions`):
  * Ubuntu (R-devel, R-release, R-oldrel-1 through R-oldrel-4)
  * macOS ARM64 (R-release, CRAN and Homebrew)
  * Windows (R-devel, R-release)

## R CMD check results

* Local `R CMD check --as-cran` (`bigrquerystorage_1.3.2.tar.gz`, live BigQuery
  integration tests enabled via `meztez-testing`):
  * `0 errors | 0 warnings | 1 note`
  * `checking CRAN incoming feasibility ... OK`
  * `checking tests ... OK` (prior full `test_package()` run on `e08e5aa`:
    `387 PASS | 0 FAIL | 0 WARN | 0 SKIP`; final build adds `bqs_client_state()`
    lazy-channel assertions plus fresh-process exit stress check: `5/5` clean
    exits for both `bqs_client()` and `bqs_table_download()`).
  * `checking PDF version of manual ... OK`
  * `checking HTML version of manual ... OK`
  * `NOTE`: standard Fedora system compiler flags
    (`-Werror=format-security`, `-Wp,-D_GLIBCXX_ASSERTIONS`,
    `-Wp,-U_FORTIFY_SOURCE,-D_FORTIFY_SOURCE=3`, `-march=x86-64`,
    `-mno-omit-leaf-frame-pointer`, `-mtls-dialect=gnu2`).
* GitHub Actions (`meztez/bigrquerystorage` PR #99): prior rerun `53028818769`
  passed macOS (CRAN & Homebrew) and Ubuntu (`release`, `oldrel-1..4`) with
  Windows/`devel` finishing; pushing this commit triggers a fresh full matrix
  run including the release-only fresh-process exit teardown check.
* `urlchecker::url_check()`: all 18 URLs OK.

## Downstream dependencies

* The only CRAN reverse dependency is `bigrquery`; `1.3.2` preserves the exact
  4-export `NAMESPACE` and API contract.
