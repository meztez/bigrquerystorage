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
  }
})

test_that("bqs_auth delegates GRPC_DEFAULT_SSL_ROOTS_FILE_PATH to gRPC", {
  skip_if_not_installed("bigrquery")
  skip_if_not_installed("testthat", "3.0.0")

  old_roots <- Sys.getenv("GRPC_DEFAULT_SSL_ROOTS_FILE_PATH", unset = NA_character_)
  on.exit({
    if (is.na(old_roots)) {
      Sys.unsetenv("GRPC_DEFAULT_SSL_ROOTS_FILE_PATH")
    } else {
      Sys.setenv(GRPC_DEFAULT_SSL_ROOTS_FILE_PATH = old_roots)
    }
    bqs_deauth()
  }, add = TRUE)

  bqs_deauth()
  Sys.setenv(GRPC_DEFAULT_SSL_ROOTS_FILE_PATH = "/etc/ssl/cert.pem")

  captured_root <- NULL
  testthat::local_mocked_bindings(
    bq_has_token = function(...) FALSE,
    .package = "bigrquery"
  )
  testthat::local_mocked_bindings(
    bqs_client = function(client_info, service_configuration, refresh_token = "",
                          access_token = "", root_certificate = "", ...) {
      captured_root <<- root_certificate
      structure(list(), class = "mock_bqs_client")
    }
  )

  bqs_auth()
  expect_identical(captured_root, "")
})
