test_that("bqs_client constructs lazily and cleans up without error", {
  svc <- system.file(
    "bqs_config/bigquerystorage_grpc_service_config.json",
    package = "bigrquerystorage",
    mustWork = TRUE
  )

  client_default <- bqs_client(
    client_info = "bigrquerystorage-test",
    service_configuration = svc,
    access_token = "dummy",
    root_certificate = "",
    target = "127.0.0.1:1"
  )
  expect_type(client_default, "externalptr")
  st_default <- bqs_client_state(client_default)
  expect_identical(st_default$read_channels, 1L)
  expect_identical(st_default$write_channels, 0L)
  expect_identical(st_default$read_state, "IDLE")

  roots <- system.file("roots.pem", package = "bigrquerystorage")
  if (nzchar(roots) && file.exists(roots)) {
    client_explicit <- bqs_client(
      client_info = "bigrquerystorage-test",
      service_configuration = svc,
      access_token = "dummy",
      root_certificate = roots,
      target = "127.0.0.1:1"
    )
    expect_type(client_explicit, "externalptr")
    st_explicit <- bqs_client_state(client_explicit)
    expect_identical(st_explicit$read_channels, 1L)
    expect_identical(st_explicit$write_channels, 0L)
    expect_identical(st_explicit$read_state, "IDLE")
  }
})

test_that("bqs_auth delegates GRPC_DEFAULT_SSL_ROOTS_FILE_PATH to gRPC and reloads if changed", {
  skip_if_not_installed("bigrquery")
  skip_if_not_installed("testthat", "3.0.0")

  old_roots <- Sys.getenv("GRPC_DEFAULT_SSL_ROOTS_FILE_PATH", unset = NA_character_)
  had_default <- exists("default_ssl_roots", envir = .global, inherits = FALSE)
  old_default <- if (had_default) .global$default_ssl_roots else NULL
  on.exit({
    if (is.na(old_roots)) {
      Sys.unsetenv("GRPC_DEFAULT_SSL_ROOTS_FILE_PATH")
    } else {
      Sys.setenv(GRPC_DEFAULT_SSL_ROOTS_FILE_PATH = old_roots)
    }
    if (had_default) {
      .global$default_ssl_roots <- old_default
    } else if (exists("default_ssl_roots", envir = .global, inherits = FALSE)) {
      rm("default_ssl_roots", envir = .global)
    }
    bqs_deauth()
  }, add = TRUE)

  if (exists("default_ssl_roots", envir = .global, inherits = FALSE)) {
    rm("default_ssl_roots", envir = .global)
  }
  bqs_deauth()
  Sys.setenv(GRPC_DEFAULT_SSL_ROOTS_FILE_PATH = "/etc/ssl/cert.pem")

  captured_roots <- character()
  testthat::local_mocked_bindings(
    bq_has_token = function(...) FALSE,
    .package = "bigrquery"
  )
  testthat::local_mocked_bindings(
    bqs_client = function(client_info, service_configuration, refresh_token = "",
                          access_token = "", root_certificate = "", ...) {
      captured_roots <<- c(captured_roots, root_certificate)
      structure(list(), class = "mock_bqs_client")
    }
  )

  # First auth delegates to gRPC's shared default root store
  bqs_auth()
  expect_identical(captured_roots, "")

  # Re-auth with unchanged env var continues delegating to the shared store
  bqs_deauth()
  bqs_auth()
  expect_identical(captured_roots, c("", ""))

  # Changing the env var mid-session falls back to passing the new path explicitly
  bqs_deauth()
  Sys.setenv(GRPC_DEFAULT_SSL_ROOTS_FILE_PATH = "/tmp/custom-roots.pem")
  bqs_auth()
  expect_identical(captured_roots, c("", "", "/tmp/custom-roots.pem"))
})
