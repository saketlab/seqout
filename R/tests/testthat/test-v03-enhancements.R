test_that("sample_microbes sends exclude_background matching the server contract", {
  seen <- list()
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen[[length(seen) + 1L]] <<- list(...)
      list(
        measurable = TRUE, n_runs = 1L,
        by_organism = list(), detections = list(),
        by_kingdom = list(), control_kingdoms = list()
      )
    }
  )
  sample_microbes("GSM1", con = rest_con())
  expect_true(isTRUE(seen[[1]]$exclude_background))
  expect_null(seen[[1]]$include_background)

  sample_microbes("GSM1", include_background = TRUE, con = rest_con())
  expect_false(isTRUE(seen[[2]]$exclude_background))
})

test_that("sample_search translates single_cell = 'flag' before empty-filter check", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen <<- list(...)
      list(total = 1L, samples = list(list(sample = "GSM1", pentimento_screened = TRUE)))
    }
  )
  out <- suppressWarnings(sample_search(single_cell = "flag", limit = 5, con = rest_con()))
  expect_equal(nrow(out), 1L)
  expect_true(isTRUE(seen$single_cell_only))
  expect_true(isTRUE(out$pentimento_screened[1]))
})

test_that("project_single_cell passes all_rows and feeds microbe_detections()", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen <<- list(...)
      list(
        study_accession = "GSE1",
        n_samples_detailed = 1L,
        samples = list(list(
          sample_accession = "GSM1",
          cells = 100L,
          screened = TRUE,
          detections = list(list(
            organism = "Hepatitis B virus",
            kingdom = "viral",
            tier = "confirmed",
            breadth_frac = 0.42
          ))
        ))
      )
    }
  )
  sc <- project_single_cell("GSE1", all_rows = TRUE, con = rest_con())
  expect_equal(seen$all_rows, TRUE)
  expect_true(isTRUE(sc$screened[1]))
  flat <- microbe_detections(sc)
  expect_equal(nrow(flat), 1L)
  expect_equal(flat$sample, "GSM1")
  expect_equal(flat$organism, "Hepatitis B virus")
})

test_that("seqout_search_nl supports source, dry_run and warns on excluded", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen <<- list(...)
      list(
        total = 0L, took_ms = 1.0, results = list(),
        parsed = list(
          q = "liver",
          filters = list(organism = "Homo sapiens"),
          excluded = list("mouse"),
          warnings = list()
        )
      )
    }
  )
  expect_warning(
    res <- seqout_search_nl("human liver not mouse", source = "geo", dry_run = TRUE, con = rest_con()),
    "mouse"
  )
  expect_equal(nrow(res), 0L)
  expect_equal(seen$source, "geo")
  expect_equal(seen$dry_run, TRUE)
})

test_that("local date filtering and year sorting prefer published_at over updated_at", {
  tbl <- tibble::tibble(
    accession = c("GSE_OLD_PUB", "GSE_NEW_PUB", "GSE_FALLBACK"),
    published_at = c("2020-05-01", "2024-06-01", NA_character_),
    updated_at = c("2025-01-01", "2024-06-02", "2023-03-01")
  )
  kept <- seqout:::.apply_local_filters(tbl, list(date_from = "2023-01-01"))
  expect_equal(kept$accession, c("GSE_NEW_PUB", "GSE_FALLBACK"))
  sorted <- seqout:::.sort_results(kept, "year", "desc")
  expect_equal(sorted$accession, c("GSE_NEW_PUB", "GSE_FALLBACK"))
})

test_that("project_similar and dataset$similar work and return empty tibble on 404", {
  seen_paths <- character(0)
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen_paths <<- c(seen_paths, path)
      if (grepl("GSE404", path, fixed = TRUE)) {
        return(NULL)
      }
      list(
        accession = "GSE168652",
        total = 2L,
        similar = list(
          list(accession = "GSE1", distance = 0.12, title = "A", organisms = list("Homo sapiens"), source = "geo"),
          list(accession = "GSE2", distance = 0.25, title = "B", organisms = NULL, source = "geo")
        )
      )
    }
  )
  sim <- ProjectSimilar("gse168652", limit = 2, con = rest_con())
  expect_equal(sim$accession, c("GSE1", "GSE2"))
  expect_equal(attr(sim, "accession"), "GSE168652")

  empty <- project_similar("GSE404", con = rest_con())
  expect_equal(nrow(empty), 0L)
  expect_named(empty, c("accession", "distance", "title", "organisms", "source"))

  d <- seqout_get("GSE168652", con = rest_con())
  expect_equal(d$similar$accession, c("GSE1", "GSE2"))
  expect_error(project_similar("GSE1", con = fake_con()), "REST API")
})

test_that("convert_accessions chunks at 200 and validates db", {
  chunks <- integer(0)
  testthat::local_mocked_bindings(
    .api_post = function(con, path, body, ...) {
      chunks <<- c(chunks, length(body$accessions))
      list(
        total = length(body$accessions),
        results = lapply(body$accessions, function(a) {
          list(
            input = a, valid = TRUE, exists = TRUE, kind = "series",
            database = "geo", project = a,
            related = list(sra = list("SRP1")),
            targets = if (!is.null(body$db)) list("SRP1") else NULL
          )
        })
      )
    }
  )
  accs <- paste0("GSE", seq_len(250))
  out <- ConvertAccessions(accs, db = "sra", con = rest_con())
  expect_equal(chunks, c(200L, 50L))
  expect_equal(nrow(out), 250L)
  expect_equal(out$targets[[1]], "SRP1")

  expect_equal(nrow(convert_accessions(character(0), con = rest_con())), 0L)
  expect_error(convert_accessions("GSE1", db = "nope", con = rest_con()), "must be one of")
  expect_error(convert_accessions("GSE1", con = fake_con()), "REST API")
})

test_that("tissue_microbes filters client-side by cohort, tissue, organism and background", {
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      list(
        min_studies = 2L,
        min_screened = 200L,
        tissues = list(
          list(cohort = "human", tissue = "liver", uberon = "UBERON:0002107", screened = 500L),
          list(cohort = "mouse", tissue = "liver", uberon = "UBERON:0002107", screened = 300L)
        ),
        cells = list(
          list(
            cohort = "human", tissue = "liver", organism = "Hepatitis B virus",
            class = "virus", is_background = FALSE, screened = 500L,
            positives = 25L, studies = 6L, rate_pct = 5.0
          ),
          list(
            cohort = "human", tissue = "liver", organism = "Cutibacterium acnes",
            class = "bacteria", is_background = TRUE, screened = 500L,
            positives = 100L, studies = 10L, rate_pct = 20.0
          ),
          list(
            cohort = "mouse", tissue = "liver", organism = "Murine leukemia virus",
            class = "virus", is_background = FALSE, screened = 300L,
            positives = 15L, studies = 4L, rate_pct = 5.0
          )
        )
      )
    }
  )
  out <- TissueMicrobes(
    cohort = "human", tissue = "LIVER", organism = "hepatitis",
    exclude_background = TRUE, con = rest_con()
  )
  expect_equal(nrow(out), 1L)
  expect_equal(out$organism, "Hepatitis B virus")
  expect_equal(attr(out, "min_studies"), 2L)
  expect_equal(nrow(attr(out, "tissues")), 1L)
  expect_error(tissue_microbes(con = fake_con()), "REST API")
})

test_that("list_sample_values lists enriched columns and top values", {
  seen_path <- NULL
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen_path <<- path
      if (identical(path, "/stats/enriched")) {
        return(list(
          enriched_projects = 100,
          enriched_samples = 1000,
          columns = list(list(name = "tissue", filled = 900, distinct = 120))
        ))
      }
      list(column = "tissue", values = list(list(value = "liver", count = 400)))
    }
  )
  cols <- ListSampleValues(con = rest_con())
  expect_equal(cols$name, "tissue")
  expect_equal(attr(cols, "enriched_projects"), 100)

  vals <- ListSampleValues("TISSUE", limit = 10, con = rest_con())
  expect_equal(seen_path, "/stats/enriched/tissue")
  expect_equal(vals$value, "liver")
  expect_error(list_sample_values("not_a_col", con = rest_con()), "not a harmonised sample column")
  # the same guess every filter check makes
  expect_error(list_sample_values("tisue", con = rest_con()), "Did you mean .*tissue")
  expect_error(list_sample_values(con = fake_con()), "REST API")
})

test_that("last_updated and search_investigators parse server envelopes", {
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      if (identical(path, "/stats/last-updated")) {
        return(list(
          last_updated = "2026-11-19T00:00:00Z",
          by_source = list(geo = "2026-11-19T00:00:00Z", sra = "2026-11-18T00:00:00Z"),
          server_version = "1.9.0"
        ))
      }
      list(
        matched_projects = 42L,
        scoped_projects = 40L,
        covered_projects = 30L,
        senior_only = TRUE,
        total = 1L,
        investigators = list(list(
          name = "Jane Doe", n_projects = 8L, n_papers = 6L, center_name = "Inst X"
        ))
      )
    }
  )
  lu <- LastUpdated(con = rest_con())
  expect_equal(lu$source, c("geo", "sra"))
  expect_equal(attr(lu, "server_version"), "1.9.0")

  inv <- SearchInvestigators("liver", organism = "Homo sapiens", limit = 10, con = rest_con())
  expect_equal(inv$name, "Jane Doe")
  expect_equal(attr(inv, "matched_projects"), 42L)
  expect_error(search_investigators("liver", bad_filter = 1, con = rest_con()), "investigator filter")
  expect_error(search_investigators("liver", con = fake_con()), "REST API")
})

test_that("country helpers handle alpha-2, alpha-3, Namibia 'NA', aliases and CountryProjects", {
  expect_equal(
    CountryCodeToName(c("IN", "IND", "us", "NA", NA_character_, "XYZ")),
    c("India", "India", "United States of America", "Namibia", NA_character_, NA_character_)
  )
  expect_equal(CountryNameToCode("united states"), "USA")
  expect_equal(CountryNameToCode("United States", alpha2 = TRUE), "US")
  expect_equal(CountryNameToCode("UK", alpha2 = TRUE), "GB")
  expect_equal(CountryNameToCode("Taiwan", alpha2 = TRUE), "TW")

  seen <- character(0)
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      seen <<- c(seen, path)
      list(total = 0L, count = 0L, offset = 0L, results = list())
    }
  )
  CountryProjects("India", limit = 5, con = rest_con())
  CountryProjects("IND", limit = 5, con = rest_con())
  expect_equal(seen, c("/country/IN/projects", "/country/IN/projects"))
})

test_that("map_to_ontology validates and normalizes ontology when fuzzy = FALSE", {
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      list(name = "T cell", xrefs = list("CL:0000084", "UBERON:0000178"), synonyms = list())
    }
  )
  df <- tibble::tibble(cell = c("T cell", NA_character_))
  out <- MapToOntology(df, "cell", ontology = "cl", fuzzy = FALSE, con = rest_con())
  expect_equal(out$cell_ontology_id, c("CL:0000084", NA_character_))
  expect_error(MapToOntology(df, "cell", ontology = "BOGUS", fuzzy = FALSE, con = rest_con()), "not an ontology")
})

test_that("dataset$bams errors on Parquet and narrows to run on REST", {
  expect_error(seqout_get("SRP1", con = fake_con())$bams, "REST API")

  testthat::local_mocked_bindings(
    resolve_study = function(accession, con = .con()) "SRP1",
    .api_get = function(con, path, ...) {
      list(bams = list(
        list(run_accession = "SRR1", experiment_accession = "SRX1", filename = "a.bam"),
        list(run_accession = "SRR2", experiment_accession = "SRX2", filename = "b.bam")
      ))
    }
  )
  expect_equal(seqout_get("SRR1", con = rest_con())$bams$run_accession, "SRR1")
  expect_equal(nrow(seqout_get("SRR999", con = rest_con())$bams), 0L)
})

test_that("accession_kind recognizes CRS GSA samples", {
  expect_equal(AccessionKind("CRS000001"), "sample")
  expect_equal(AccessionKind("CRS000001", archive = TRUE)[["archive"]], "gsa")
})

test_that("seqout_sex accepts sparse Matrix inputs directly", {
  testthat::skip_if_not_installed("SexSeek")
  testthat::skip_if_not_installed("genevintage")
  testthat::skip_if_not_installed("Matrix")
  path <- system.file("extdata", "sex", "GSE135251-liver-excerpt.tsv.gz", package = "seqout")
  liver <- as.matrix(read.delim(path, row.names = 1, check.names = FALSE))
  sp <- Matrix::Matrix(liver, sparse = TRUE)
  calls <- SeqoutSex(sp, group = colnames(sp))
  expect_s3_class(calls, "seqout_sex")
  expect_identical(nrow(calls), ncol(sp))
  expect_true(all(calls$confidence == "high"))
})

test_that("counts supports sample = 'first' and genes = on Seqout2Seurat / Seqout2SCE", {
  dir <- withr::local_tempdir()
  f1 <- file.path(dir, "GSM1_counts.tsv")
  f2 <- file.path(dir, "GSM2_counts.tsv")
  writeLines(c("gene\tc1\tc2", "TP53\t1\t4", "EGFR\t2\t5", "ACTB\t3\t6"), f1)
  writeLines(c("gene\tc1\tc2", "TP53\t7\t1", "EGFR\t8\t2", "ACTB\t9\t3"), f2)

  files <- tibble::tibble(
    url = c(f1, f2), role = c("table", "table"),
    sample = c("GSM1", "GSM2"),
    platform = NA_character_, member = NA_character_,
    name = basename(c(f1, f2))
  )
  handle <- structure(
    list(
      con = rest_con(), accession = "GSE123", assay = "rna",
      feature_type = NULL, cache_dir = dir, progress = FALSE,
      cache = new.env(parent = emptyenv())
    ),
    class = "seqout_counts"
  )
  assign("files", files, envir = handle$cache)
  assign("n_samples", 2L, envir = handle$cache)
  units <- seqout:::.counts_units(handle, preferred_only = FALSE)
  counts <- structure(
    seqout:::.units_tibble(units),
    class = c("seqout_counts", "tbl_df", "tbl", "data.frame"),
    .counts_handle = handle
  )

  m <- SeqoutMatrix(counts, sample = "first", genes = c("TP53", "ACTB"), sample_metadata = FALSE)
  expect_equal(rownames(m$X), c("TP53", "ACTB"))
  expect_equal(m$sample, "GSM1")

  if (requireNamespace("SeuratObject", quietly = TRUE)) {
    obj <- Seqout2Seurat(counts, sample = "first", genes = c("TP53", "ACTB"), sample_metadata = FALSE, progress = FALSE)
    expect_equal(nrow(obj), 2L)
  }
  if (requireNamespace("SingleCellExperiment", quietly = TRUE)) {
    sce <- Seqout2SCE(counts, sample = "first", genes = c("TP53", "ACTB"), sample_metadata = FALSE, progress = FALSE)
    expect_equal(nrow(sce), 2L)
  }
})
