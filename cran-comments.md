## Resubmission / prompt patch release note

This is a prompt bugfix release (`1.3.1`, 4 days after `1.3.0`) to address two
regressions introduced in `1.3.0` and reported by the `bigrquery` maintainer:

* Fix a use-after-free segfault on Linux when downloading single-batch fallback
  columns (such as `STRUCT` columns containing strings) (#94).
* Fix silent coercion of incompatible column types or unparseable values to
  `NULL` in `bqs_table_upload()` (#96).

## Test environments

* Local Fedora Linux 45 (x86_64), R 4.6.2 (GCC 16.2)
* GitHub Actions (`https://github.com/meztez/bigrquerystorage/actions`):
  * Ubuntu (R-devel, R-release, R-oldrel-1 through R-oldrel-4)
  * macOS ARM64 (R-release, CRAN and Homebrew)
  * Windows (R-devel, R-release)

## R CMD check results

0 errors | 0 warnings | 1 note

* `Days since last update: 4` — prompt patch release for the two `1.3.0`
  regressions described above.
* Local Fedora checks also report the standard system compiler flag NOTE
  (`-Werror=format-security`, `-D_FORTIFY_SOURCE=3`, etc.); all 10 GitHub
  Actions jobs pass with 0 errors and 0 warnings (including live BigQuery
  integration tests: 383 PASS, 0 FAIL, 0 WARN).
* `urlchecker::url_check()`: all URLs OK.

## Downstream dependencies

* The only CRAN reverse dependency is `bigrquery`; both fixes in `1.3.1`
  directly address regressions affecting `bigrquery`'s Arrow download/upload
  integration with `bigrquerystorage` 1.3.0.
