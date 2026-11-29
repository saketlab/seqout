test_that("a search needs a query or at least one filter", {
  expect_error(seqout_search(con = rest_con()), "at least one filter")
})

test_that("an unknown filter is refused, with the valid set listed", {
  expect_error(
    seqout_search("liver", min_samples = 10, con = rest_con()),
    "min_samples"
  )
  expect_error(
    seqout_search("liver", assay = "RNA-seq", con = rest_con()),
    "not a search filter"
  )
})

test_that("filters must be named", {
  expect_error(seqout_search("liver", "geo", con = rest_con()), "must be named")
})

test_that("the filter set is the API's, less the names that meant two things", {
  # Date filters use updated_at consistently across endpoints. Each row
  # returns center_name for local filtering.
  expect_setequal(seqout:::.search_filters, c(
    "db", "source", "organism", "library_strategy", "library_source",
    "platform", "country", "journal", "instrument_model", "multi_platform",
    "date_from", "date_to", "long_read", "case_sensitive",
    "assay_l1", "assay_l2",
    "published_after", "published_before",
    "pub_date_after", "pub_date_before",
    "sample_tissue", "sample_disease", "sample_cell_type",
    "geo_country", "geo_country_code", "geo_country_code_iso2",
    "geo_city", "geo_state", "geo_district", "geo_postcode",
    "geo_lat", "geo_lng", "geo_radius_km"
  ))
  expect_false(any(c("year_from", "year_to", "center") %in% seqout:::.search_filters))
})

test_that("search is REST only; Parquet is pointed at query()", {
  expect_error(
    seqout_search("liver", con = seqout_connect("parquet", quiet = TRUE)),
    "query"
  )
})

test_that("library_source is the one filter assay_l1 cannot be combined with", {
  expect_error(
    seqout_search("liver",
      library_source = "TRANSCRIPTOMIC", assay_l1 = "Transcriptomic",
      con = rest_con()
    ),
    "cannot be combined with"
  )
})

test_that("dates are validated before they leave R", {
  expect_error(
    seqout_search("liver", date_from = "2020", con = rest_con()),
    "yyyy-mm-dd"
  )
  expect_error(
    seqout_search("liver", date_from = as.Date("2020-01-01"), con = rest_con()),
    "yyyy-mm-dd"
  )
})

test_that("the endpoint is chosen from the filters, not by the caller", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- list(
        path = path, params = params, max_pages = max_pages
      )
      tibble::tibble()
    }
  )

  seqout_search("liver", con = rest_con())
  seqout_search("liver", journal = "Nature", country = "Japan", con = rest_con())
  seqout_search("liver", source = "geo", con = rest_con())
  seqout_search("liver", db = "geo", assay_l1 = "Transcriptomic", con = rest_con())
  seqout_search("liver", sample_tissue = "liver", con = rest_con())

  expect_equal(seen[[1]]$path, "/search")

  # Route to /search to preserve study-country semantics.
  expect_equal(seen[[2]]$path, "/search")

  # db and source name the same thing, and each endpoint gets its own spelling.
  expect_equal(seen[[3]]$path, "/search")
  expect_equal(seen[[3]]$params$db, "geo")

  expect_equal(seen[[4]]$path, "/search/structured")
  expect_equal(seen[[4]]$params$source, "geo")
  expect_null(seen[[4]]$params$db)

  # The enriched-sample filters are structured-only too.
  expect_equal(seen[[5]]$path, "/search/structured")
  expect_equal(seen[[5]]$params$sample_tissue, "liver")
})

test_that("the day bounds survive a structured search, applied in R", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- list(path = path, params = params)
      tibble::tibble(
        accession = c("A", "B", "C"),
        updated_at = c("2023-06-01", "2024-06-01", "2025-06-01")
      )
    }
  )

  out <- seqout_search("liver",
    assay_l1 = "Transcriptomic", date_from = "2024-01-01",
    con = rest_con()
  )

  # Not sent: the endpoint silently drops it.
  expect_null(seen[[1]]$params$date_from)
  expect_equal(seen[[1]]$path, "/search/structured")
  expect_equal(out$accession, c("B", "C"))
})

test_that("sortby reorders a structured search rather than being dropped", {
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      expect_null(params$sortby)
      tibble::tibble(
        accession = c("A", "B", "C"),
        citation_count = c("7", "108", NA)
      )
    }
  )

  out <- seqout_search("liver",
    assay_l1 = "Transcriptomic", sortby = "citations",
    con = rest_con()
  )
  expect_equal(out$accession, c("B", "A", "C"))
})

test_that("limit asks for only the pages it needs; no limit asks for all", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- max_pages
      tibble::tibble()
    }
  )
  seqout_search("liver", limit = 500, con = rest_con())
  seqout_search("liver", con = rest_con())
  expect_equal(seen[[1]], 3)
  expect_equal(seen[[2]], Inf)
})

test_that("paging maps the response's cursor names onto the request's", {
  # The server answers with rank/accession (or sort_value/accession). The
  # request spells them cursor_rank/cursor_acc/cursor_sort. A wrong mapping
  # leaves the cursor NULL and re-fetches page 1 forever.
  seen <- list()
  page <- 0
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      page <<- page + 1
      seen[[page]] <<- list(...)
      list(
        results = list(list(accession = paste0("GSE", page))),
        next_cursor = list(rank = 10 - page, accession = paste0("GSE", page)),
        total = 3, took_ms = 1
      )
    }
  )

  out <- seqout:::.paginate_api(fake_con(), "/search", list(q = "x"), max_pages = 3)
  expect_equal(out$accession, c("GSE1", "GSE2", "GSE3"))
  expect_null(seen[[1]]$cursor_acc)
  expect_equal(seen[[2]]$cursor_acc, "GSE1")
  expect_equal(as.numeric(seen[[2]]$cursor_rank), 9)
  expect_equal(seen[[3]]$cursor_acc, "GSE2")
})

test_that("an explicit sortby pages on sort_value, not rank", {
  seen <- list()
  page <- 0
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      page <<- page + 1
      seen[[page]] <<- list(...)
      list(
        results = list(list(accession = paste0("GSE", page))),
        next_cursor = list(sort_value = "42", accession = paste0("GSE", page))
      )
    }
  )
  seqout:::.paginate_api(fake_con(), "/search", list(q = "x"), max_pages = 2)
  expect_equal(seen[[2]]$cursor_sort, "42")
  expect_null(seen[[2]]$cursor_rank)
})

test_that("paging stops on an empty page rather than looping", {
  page <- 0
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      page <<- page + 1
      list(results = list(), next_cursor = list(rank = 1, accession = "GSE1"))
    }
  )
  out <- seqout:::.paginate_api(fake_con(), "/search", list(q = "x"), max_pages = Inf)
  expect_equal(nrow(out), 0)
  expect_equal(page, 1)
})

test_that("the rank cursor keeps full float8 precision", {
  # httr2 formats a bare double with getOption("digits") = 7 sig digits.
  # Rounded up, that re-returns the boundary row. Rounded down, it skips rows.
  rank <- 0.57102183997631073
  seen <- list()
  page <- 0
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      page <<- page + 1
      seen[[page]] <<- list(...)
      list(
        results = list(list(accession = paste0("GSE", page))),
        next_cursor = list(rank = rank, accession = "GSE1")
      )
    }
  )
  seqout:::.paginate_api(fake_con(), "/search", list(q = "x"), max_pages = 2)

  expect_type(seen[[2]]$cursor_rank, "character")
  expect_identical(as.numeric(seen[[2]]$cursor_rank), rank)
  expect_false(identical(seen[[2]]$cursor_rank, format(rank)))
})

test_that("what counts as boolean matches the server's own trigger", {
  # Mirrors _TRIGGER in the API's boolean_query.py. If these disagree, the
  # guard below fires on the wrong queries.
  expect_true(seqout:::.is_boolean_query('("aging" OR "aged")'))
  expect_true(seqout:::.is_boolean_query("liver NOT mouse"))
  expect_true(seqout:::.is_boolean_query("immun*"))
  expect_true(seqout:::.is_boolean_query('"hepatocellular carcinoma"'))

  # Lowercase operators and bare words leave structured parsing off.
  expect_false(seqout:::.is_boolean_query("colon or gut"))
  expect_false(seqout:::.is_boolean_query("liver cancer"))
  expect_false(seqout:::.is_boolean_query(NULL))
})

test_that("structured is forwarded, and only when asked for", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- params
      tibble::tibble()
    }
  )

  seqout_search("liver cancer", con = rest_con())
  seqout_search("liver cancer", structured = TRUE, con = rest_con())

  expect_null(seen[[1]]$structured)
  expect_equal(seen[[2]]$structured, "true")
})

test_that("case_sensitive is sent to the full-text search only", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- params
      tibble::tibble()
    }
  )

  seqout_search("LINE", case_sensitive = TRUE, con = rest_con())
  expect_equal(seen[[1]]$case_sensitive, TRUE)

  # /search/structured has no case-sensitive match, so it must not be dropped silently.
  expect_error(
    seqout_search("LINE", case_sensitive = TRUE, assay_l1 = "Transcriptomic", con = rest_con()),
    "cannot be combined with"
  )
})

test_that("a boolean query is refused rather than flattened into words", {
  # The structured endpoint has no boolean parser, so liver NOT mouse
  # comes back as everything that matches liver, not and mouse.
  expect_error(
    seqout_search("liver NOT mouse", assay_l1 = "Transcriptomic", con = rest_con()),
    "boolean"
  )
  expect_error(
    seqout_search("liver", structured = TRUE, assay_l1 = "Transcriptomic", con = rest_con()),
    "boolean"
  )
})

test_that("structured takes a single TRUE or FALSE", {
  expect_error(seqout_search("liver", structured = "yes", con = rest_con()), "TRUE")
  expect_error(seqout_search("liver", structured = NA, con = rest_con()), "TRUE")
})

test_that("term expansion is switched off with one flag, and off by name", {
  seen <- list()
  testthat::local_mocked_bindings(
    .paginate_api = function(con, path, params, max_pages = 1) {
      seen[[length(seen) + 1]] <<- params
      tibble::tibble()
    }
  )

  seqout_search("liver", con = rest_con())
  seqout_search("liver", expand = FALSE, con = rest_con())
  seqout_search("liver", exclude_ontology = c("mesh", "CVCL"), con = rest_con())

  # Expansion off and structured both mean exact terms: one server flag.
  expect_null(seen[[1]]$structured)
  expect_null(seen[[1]]$exclude_ontology)
  expect_equal(seen[[2]]$structured, "true")

  # One comma-joined parameter with server-spelled ids. An unknown name
  # silently keeps every synonym.
  expect_equal(seen[[3]]$exclude_ontology, "MeSH,CVCL")
})

test_that("an ontology outside the eight is refused", {
  expect_error(
    seqout_search("liver", exclude_ontology = "MESHY", con = rest_con()),
    "not an ontology"
  )
})

test_that("a structured search has no ontologies to switch off", {
  expect_error(
    seqout_search("liver",
      assay_l1 = "Transcriptomic", exclude_ontology = "MeSH",
      con = rest_con()
    ),
    "cannot be combined with"
  )
})

test_that("every filter set is drawn from the one the caller may name", {
  # An unlisted date bound skips its check and 422s.
  expect_true(all(seqout:::.structured_only %in% seqout:::.search_filters))
  expect_true(all(seqout:::.fulltext_only %in% seqout:::.search_filters))
  expect_true(all(seqout:::.date_filters %in% seqout:::.search_filters))
  expect_true(all(seqout:::.local_filters %in% seqout:::.fulltext_only))
})

test_that("the new time bounds are validated the same way the old ones are", {
  expect_error(
    seqout_search("liver", published_after = "2020", con = rest_con()),
    "yyyy-mm-dd"
  )
})

test_that("facets need a query, and refuse a filter the endpoint has not got", {
  expect_error(search_facets("", con = rest_con()), "non-empty")
  expect_error(
    search_facets("liver", assay_l1 = "Transcriptomic", con = rest_con()),
    "not a facet filter"
  )
})

test_that("facets flatten to one row per value, with numeric counts", {
  out <- seqout:::.facets_to_tibble(list(
    organism = list(
      list(value = "Homo sapiens", count = 12, score = 3.5),
      list(value = "Mus musculus", count = 4, score = 1.25)
    ),
    country = list(list(value = "Japan", count = 2, score = 0))
  ))
  expect_equal(nrow(out), 3)
  expect_setequal(unique(out$facet), c("organism", "country"))
  expect_type(out$count, "double")
  expect_equal(out$count[out$value == "Homo sapiens"], 12)
})

test_that("no facets is an empty tibble of the right shape, not an error", {
  # A response without the key gives NULL. Both must type the same.
  for (empty in list(list(), NULL)) {
    out <- seqout:::.facets_to_tibble(empty)
    expect_equal(nrow(out), 0)
    expect_named(out, c("facet", "value", "count", "score"))
  }
})

test_that("facets and suggestions are REST only", {
  parquet <- fake_con(backend = "parquet")
  expect_error(search_facets("liver", con = parquet), "REST API")
  expect_error(search_suggest("liver", con = parquet), "REST API")
})

test_that("a suggestion needs one non-empty query", {
  expect_error(search_suggest(c("a", "b"), con = rest_con()), "non-empty")
})

test_that("nothing to correct is still a tibble with the columns", {
  local_mocked_bindings(.api_get = function(...) list(suggestions = list()))
  out <- search_suggest("liver cancer", con = rest_con())
  expect_equal(nrow(out), 0)
  expect_named(out, c("corrected_query", "corrections"))
})

test_that("the empty shape is the shape a correction actually comes back in", {
  # The empty tibble is hand-written while the populated one is derived.
  local_mocked_bindings(
    .api_get = function(...) {
      list(suggestions = list(list(
        corrected_query = "liver cancer",
        corrections = list(list(original = "livre", suggested = "liver"))
      )))
    }
  )
  filled <- search_suggest("livre cancer", con = rest_con())
  expect_named(filled, c("corrected_query", "corrections"))
  # A correction retains its fields.
  expect_equal(filled$corrections[[1]][[1]]$suggested, "liver")
})

test_that("a sentence goes to the natural-language endpoint, and its reading comes back", {
  seen <- mock_pages(list(list(
    results = list(list(accession = "GSE1", title = "PBMC")),
    total = 7L,
    parsed = list(q = "pbmc", filters = list(organism = "Homo sapiens"), warnings = list("ignored: soon"))
  )))
  expect_warning(out <- seqout_search_nl("human PBMC soon", limit = 500), "ignored: soon")
  expect_equal(out$accession, "GSE1")
  expect_equal(attr(out, "parsed")$filters$organism, "Homo sapiens")
  expect_equal(attr(out, "total"), 7L)
  # the server caps a page at 200
  expect_equal(seen()[[1]], list(q = "human PBMC soon", limit = 200))
  expect_error(seqout_search_nl("x", con = fake_con()), "REST")
})

test_that("single_cell and microbes filter the returned rows", {
  mock_pages(list(list(
    results = list(
      list(accession = "GSE1", is_single_cell = TRUE),
      list(accession = "GSE2", is_single_cell = TRUE),
      list(accession = "GSE3", is_single_cell = FALSE),
      list(accession = "GSE4", is_single_cell = TRUE)
    ),
    total = 4L
  )))
  # GSE4 is unscreened: it is neither "found" nor "none"
  state <- c(GSE1 = "found", GSE2 = "none", GSE3 = "none", GSE4 = NA)
  local_mocked_bindings(.microbe_state = function(accession, con) state[[accession]])

  expect_equal(seqout_search("x", single_cell = TRUE, con = rest_con())$accession, c("GSE1", "GSE2", "GSE4"))
  expect_equal(seqout_search("x", microbes = "none", con = rest_con())$accession, c("GSE2", "GSE3"))
  expect_equal(
    seqout_search("x", single_cell = TRUE, microbes = "none", con = rest_con())$accession, "GSE2"
  )
  expect_error(seqout_search("x", microbes = "some", con = rest_con()), "should be one of")
})
