# Query parameter validation. The API silently ignores unknown ones.

test_that("an unknown parameter is refused, not passed on", {
  expect_error(
    seqout:::.check_query_params("kind", c("min_evidence", "limit"), "/x"),
    "not a parameter"
  )
})

test_that("the error says why silence would have been worse", {
  expect_error(
    seqout:::.check_query_params("nope", c("limit"), "/x"),
    "unfiltered"
  )
})

test_that("a near miss is suggested", {
  expect_error(
    seqout:::.check_query_params("offsets", c("limit", "offset"), "/x"),
    "offset"
  )
})

test_that("accepted parameters pass, and NULL ones are ignored", {
  expect_null(seqout:::.check_query_params(
    c("limit", "offset"), c("limit", "offset", "min_evidence"), "/x"
  ))
  expect_null(seqout:::.check_query_params(character(0), c("limit"), "/x"))
})

test_that("single_cell_studies refuses a parameter the endpoint ignores", {
  # kind appears in responses but the endpoint ignores it as a filter.
  local_mocked_bindings(
    .api_get = function(con, path, ..., null_on = integer(0), .accepts = NULL) {
      args <- list(...)
      if (!is.null(.accepts)) {
        seqout:::.check_query_params(names(args), .accepts, path)
      }
      list(studies = list())
    }
  )
  expect_error(
    seqout:::.api_get(
      fake_con(backend = "api"), "/single-cell/studies",
      kind = "matrix_only", limit = 5,
      .accepts = seqout:::.pnt_studies_params
    ),
    "kind"
  )
})

test_that("a call with no .accepts is left alone", {
  # most endpoints fix their parameters in the code above them
  local_mocked_bindings(
    .api_get = function(con, path, ..., null_on = integer(0), .accepts = NULL) {
      expect_null(.accepts)
      list(ok = TRUE)
    }
  )
  expect_true(seqout:::.api_get(fake_con(backend = "api"), "/x")$ok)
})

test_that(".api_get writes a logical in lowercase and drops NA and NULL", {
  url <- NULL
  local_mocked_bindings(
    .perform = function(req, path) {
      url <<- req$url
      NULL
    }
  )
  seqout:::.api_get(
    rest_con(), "/x",
    has_fastq = TRUE, is_long_read = FALSE, has_sra = NA, q = NULL, limit = 5
  )
  expect_match(url, "has_fastq=true", fixed = TRUE)
  expect_match(url, "is_long_read=false", fixed = TRUE)
  expect_match(url, "limit=5", fixed = TRUE)
  expect_no_match(url, "has_sra|[?&]q=")
  expect_equal(
    seqout:::.encode_query(list(a = TRUE, b = "TRUE", c = NA, d = 1L)),
    list(a = "true", b = "TRUE", d = 1L)
  )
})
