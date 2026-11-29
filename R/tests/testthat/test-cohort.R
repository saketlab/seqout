test_that("an unknown filter is rejected, and the message names the near miss", {
  expect_error(
    sample_search(tisue = "liver", con = fake_con(backend = "api")),
    "tisue"
  )
  expect_error(
    sample_search(tisue = "liver", con = fake_con(backend = "api")),
    "tissue"
  )
})


test_that("a filter given positionally is rejected", {
  expect_error(
    sample_search("liver", con = fake_con(backend = "api")),
    "must be named"
  )
})


test_that("no filter is an error rather than the whole corpus", {
  expect_error(
    sample_search(con = fake_con(backend = "api")),
    "at least one filter"
  )
})


test_that("a NULL filter does not count as a filter", {
  expect_error(
    sample_search(tissue = NULL, con = fake_con(backend = "api")),
    "at least one filter"
  )
})


test_that("sort and order are validated before the request", {
  expect_error(
    sample_search(
      tissue = "liver", sort = "; DROP TABLE",
      con = fake_con(backend = "api")
    ),
    "should be one of"
  )
  expect_error(
    sample_search(
      tissue = "liver", order = "sideways",
      con = fake_con(backend = "api")
    ),
    "should be one of"
  )
})


test_that("the Parquet backend refuses rather than returning a wrong answer", {
  expect_error(
    sample_search(tissue = "liver", con = fake_con(backend = "parquet")),
    "not in the dump"
  )
})


# Mock paging at the transport boundary.
# The returned closure needs a by-reference recorder.
.cohort_rec <- function() {
  e <- new.env(parent = emptyenv())
  e$requests <- list()
  e
}

.cohort_page_stub <- function(rec, total, cols = list()) {
  function(con, path, ...) {
    args <- list(...)
    rec$requests[[length(rec$requests) + 1]] <- c(
      offset = args$offset, limit = args$limit
    )
    n <- max(0, min(args$limit, total - args$offset))
    rows <- lapply(seq_len(n), function(i) {
      c(list(sample = paste0("GSM", args$offset + i)), cols)
    })
    nxt <- args$offset + n
    list(
      total = total, samples = rows, filters = list(tissue = "%liver%"),
      next_offset = if (nxt < total) nxt else NULL
    )
  }
}


test_that("no limit pages through the whole cohort", {
  rec <- .cohort_rec()
  local_mocked_bindings(.api_get = .cohort_page_stub(rec, total = 1200))
  out <- sample_search(tissue = "liver", con = fake_con(backend = "api"))
  expect_equal(nrow(out), 1200)
  expect_equal(attr(out, "total"), 1200L)
  expect_equal(vapply(rec$requests, `[[`, numeric(1), "offset"), c(0, 500, 1000))
})


test_that("a limit stops paging and never over-fetches", {
  rec <- .cohort_rec()
  local_mocked_bindings(.api_get = .cohort_page_stub(rec, total = 1200))
  out <- sample_search(tissue = "liver", limit = 600, con = fake_con(backend = "api"))
  expect_equal(nrow(out), 600)
  # The final request must not overfetch.
  expect_equal(vapply(rec$requests, `[[`, numeric(1), "limit"), c(500, 100))
})


test_that("a limit under one page is a single request", {
  rec <- .cohort_rec()
  local_mocked_bindings(.api_get = .cohort_page_stub(rec, total = 1200))
  out <- sample_search(tissue = "liver", limit = 30, con = fake_con(backend = "api"))
  expect_equal(nrow(out), 30)
  expect_length(rec$requests, 1)
  expect_equal(rec$requests[[1]][["limit"]], 30)
})


test_that("paging stops on an empty page rather than spinning", {
  rec <- .cohort_rec()
  local_mocked_bindings(
    .api_get = function(con, path, ...) {
      args <- list(...)
      rec$requests[[length(rec$requests) + 1]] <- args$offset
      # Simulate a stale total after rows run out.
      rows <- if (args$offset == 0) {
        lapply(seq_len(500), function(i) list(sample = paste0("GSM", i)))
      } else {
        list()
      }
      list(
        total = 9999, samples = rows, filters = list(),
        next_offset = args$offset + 500
      )
    }
  )
  out <- sample_search(tissue = "liver", con = fake_con(backend = "api"))
  expect_equal(nrow(out), 500)
  expect_length(rec$requests, 2)
})


test_that("numeric columns come back typed, so sort = 'cell_count' is usable", {
  rec <- .cohort_rec()
  local_mocked_bindings(.api_get = .cohort_page_stub(
    rec,
    total = 2,
    cols = list(cell_count = 14220L, age_days = 25567.5, hpv_ambiguous = TRUE)
  ))
  out <- sample_search(tissue = "liver", con = fake_con(backend = "api"))
  expect_type(out$cell_count, "integer")
  expect_type(out$age_days, "double")
  expect_type(out$hpv_ambiguous, "logical")
  expect_type(out$sample, "character")
})


test_that("the filter set matches the shared contract, name for name", {
  # Counts alone miss a one-sided rename.
  path <- testthat::test_path("..", "..", "..", "schema", "cohort-filters.json")
  skip_if(!file.exists(path), "shared schema is outside the built package")

  schema <- jsonlite::fromJSON(path, simplifyVector = TRUE)
  expect_setequal(seqout:::.cohort_filters, schema$filters)
  expect_setequal(seqout:::.cohort_sortable, schema$sortable)
  expect_false(anyDuplicated(seqout:::.cohort_filters) > 0)
})


test_that("the returned spec covers what the server selects", {
  expect_true(all(
    c("sample", "study_accession", "cell_count", "age_days", "microbes") %in%
      names(seqout:::.cohort_spec())
  ))
  expect_false(anyDuplicated(names(seqout:::.cohort_spec())) > 0)
})


.cohort_filter_stub <- function(seen) {
  function(con, path, ...) {
    seen$args <- list(...)
    list(total = 0L, samples = list(), filters = list(), next_offset = NULL)
  }
}


test_that("filters can arrive as a list, so a cohort call can be piped", {
  seen <- new.env(parent = emptyenv())
  local_mocked_bindings(.api_get = .cohort_filter_stub(seen))
  list(tissue = "liver", sex = "female") |>
    sample_search(limit = 1, con = fake_con(backend = "api"))
  expect_equal(seen$args$tissue, "liver")
  expect_equal(seen$args$sex, "female")
})


test_that("a named filter overrides the same name in the list", {
  seen <- new.env(parent = emptyenv())
  local_mocked_bindings(.api_get = .cohort_filter_stub(seen))
  list(tissue = "liver") |>
    sample_search(tissue = "lung", limit = 1, con = fake_con(backend = "api"))
  expect_equal(seen$args$tissue, "lung")
})


test_that("an unnamed filter list is rejected like an unnamed argument", {
  expect_error(
    list("liver") |> sample_search(con = fake_con(backend = "api")),
    "must be named"
  )
})

test_that("microbe_tier and microbe_exclude_background are accepted and forwarded", {
  seen <- new.env(parent = emptyenv())
  local_mocked_bindings(.api_get = .cohort_filter_stub(seen))
  sample_search(
    microbe = "HSV1",
    microbe_tier = "any",
    microbe_exclude_background = TRUE,
    limit = 1,
    con = fake_con(backend = "api")
  )
  expect_equal(seen$args$microbe, "HSV1")
  expect_equal(seen$args$microbe_tier, "any")
  expect_true(seen$args$microbe_exclude_background)
})

test_that("microbe_detections restores numeric, integer, and logical columns", {
  tbl <- tibble::tibble(
    sample = "GSM1",
    microbes = list(list(list(
      organism = "HSV1",
      reads = 429,
      covered_bp = 16000,
      ref_bp = 152222,
      n_unitigs = 42,
      breadth_frac = 0.1051,
      kmer_mass = 30018.7,
      is_viral_evidence = FALSE,
      is_validated_viral = FALSE
    )))
  )
  d <- microbe_detections(
    tbl,
    columns = c(
      "organism", "reads", "covered_bp", "ref_bp", "n_unitigs",
      "breadth_frac", "kmer_mass", "is_viral_evidence", "is_validated_viral"
    )
  )
  expect_identical(d$reads, 429)
  expect_identical(d$covered_bp, 16000)
  expect_identical(d$ref_bp, 152222)
  expect_identical(d$n_unitigs, 42L)
  expect_identical(d$is_viral_evidence, FALSE)
  expect_identical(d$is_validated_viral, FALSE)
})

test_that("either result shape gives the same detections and sample", {
  hit <- list(list(organism = "Hepatitis B virus"))
  search <- tibble::tibble(sample = c("GSM1", "GSM2"), microbes = list(hit, list()))
  study <- tibble::tibble(sample_accession = c("GSM1", "GSM2"), detections = list(hit, list()))
  expect_identical(seqout:::.detection_rows(search), seqout:::.detection_rows(study))
  expect_identical(microbe_detections(search), microbe_detections(study))
  expect_identical(microbe_detections(study, columns = "organism")$sample, "GSM1")
  expect_null(seqout:::.detection_rows(tibble::tibble(sample = "GSM1")))
  expect_error(microbe_detections(tibble::tibble(sample = "GSM1")), "microbes")
})
