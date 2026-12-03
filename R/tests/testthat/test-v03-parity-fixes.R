test_that("10x_h5 reads features/id as rownames and features/name as var$symbol", {
  skip_if_not_installed("hdf5r")
  skip_if_not_installed("Matrix")

  dir <- withr::local_tempdir()
  path <- file.path(dir, "real_10x.h5")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  grp <- h5$create_group("matrix")
  grp[["data"]] <- c(5, 2, 1)
  grp[["indices"]] <- as.integer(c(0, 1, 2))
  grp[["indptr"]] <- as.integer(c(0, 2, 3))
  grp[["shape"]] <- as.integer(c(3, 2))
  grp[["barcodes"]] <- c("AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1")
  features <- grp$create_group("features")
  features[["id"]] <- c("ENSG00000141510", "ENSG00000075624", "chr1:100-200")
  features[["name"]] <- c("TP53", "ACTB", "chr1:100-200")
  features[["feature_type"]] <- c("Gene Expression", "Gene Expression", "Peaks")
  h5$close_all()

  res <- seqout:::.read_10x_h5(path)
  expect_identical(rownames(res$var), c("ENSG00000141510", "ENSG00000075624", "chr1:100-200"))
  expect_identical(res$var$symbol, c("TP53", "ACTB", "chr1:100-200"))
  expect_identical(res$var$feature_type, c("Gene Expression", "Gene Expression", "Peaks"))
})

test_that(".name_by_gene reads symbol/gene_name/gene_names and preserves var$gene_id", {
  skip_if_not_installed("Matrix")
  ids <- c("ENSG00000141510", "ENSG00000075624", "ENSG00000111640")
  X <- Matrix::Matrix(seq_len(6), nrow = 3, ncol = 2, sparse = TRUE, dimnames = list(ids, c("c1", "c2")))

  for (col in c("symbol", "gene_name", "Gene_Names")) {
    var <- data.frame(row.names = ids, stringsAsFactors = FALSE)
    var[[col]] <- c("TP53", "", NA_character_)
    m <- mock_matrix(X, demo_obs(), var)
    out <- seqout:::.name_by_gene(m, quiet = TRUE)
    expect_identical(rownames(out$X), c("TP53", "ENSG00000075624", "ENSG00000111640"))
    expect_identical(out$var$gene_id, ids)
  }
})

test_that(".bind_var coalesces var columns across all units on outer join", {
  skip_if_not_installed("Matrix")
  m1 <- mock_matrix(
    Matrix::Matrix(c(1, 2), nrow = 2, ncol = 1, sparse = TRUE, dimnames = list(c("ENSG1", "ENSG2"), "c1")),
    data.frame(row.names = "c1"),
    data.frame(symbol = c("TP53", "ACTB"), row.names = c("ENSG1", "ENSG2"), stringsAsFactors = FALSE)
  )
  m2 <- mock_matrix(
    Matrix::Matrix(c(3, 4), nrow = 2, ncol = 1, sparse = TRUE, dimnames = list(c("ENSG2", "ENSG3"), "c2")),
    data.frame(row.names = "c2"),
    data.frame(symbol = c("ACTB", "BRCA1"), row.names = c("ENSG2", "ENSG3"), stringsAsFactors = FALSE)
  )
  bound <- seqout:::.bind_units(list(S1 = m1, S2 = m2), join = "outer")
  expect_identical(bound$var$symbol, c("TP53", "ACTB", "BRCA1"))
})

test_that("multiome genes= subsets RNA without dropping ATAC assay", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  feats <- c("ENSG00000141510", "ENSG00000075624", "chr1:100-200", "chr1:300-400")
  X <- Matrix::Matrix(seq_len(8), nrow = 4, ncol = 2, sparse = TRUE, dimnames = list(feats, c("c1", "c2")))
  var <- data.frame(
    symbol = c("TP53", "ACTB", "chr1:100-200", "chr1:300-400"),
    feature_type = c("Gene Expression", "Gene Expression", "Peaks", "Peaks"),
    row.names = feats,
    stringsAsFactors = FALSE
  )
  m <- mock_matrix(X, demo_obs(), var)
  obj <- suppressMessages(seqout_seurat(m, genes = "TP53", multimodal = TRUE))
  expect_setequal(SeuratObject::Assays(obj), c("RNA", "ATAC"))
  expect_identical(rownames(obj[["RNA"]]), "TP53")
  expect_equal(nrow(obj[["ATAC"]]), 2L)
})

test_that(".read_modalities caps max_cells per sample unit", {
  skip_if_not_installed("Matrix")
  make_m <- function(sample, n_genes) {
    cells <- paste0("BC", seq_len(6), "-1")
    genes <- paste0("G", seq_len(n_genes))
    X <- Matrix::Matrix(1, nrow = n_genes, ncol = 6, sparse = TRUE, dimnames = list(genes, cells))
    m <- mock_matrix(X, data.frame(row.names = cells))
    m$sample <- sample
    m
  }
  u <- function(s, mod) list(sample = s, label = paste0(s, ":", mod), files = list(list(url = paste0("https://x/", s, "_", mod))))
  groups <- list(rna = list(u("GSM1", "rna"), u("GSM2", "rna")), adt = list(u("GSM1", "adt"), u("GSM2", "adt")))
  testthat::local_mocked_bindings(
    .prefetch_units = function(...) invisible(NULL),
    .read_units = function(counts, units, key = function(u) u$label, genes = NULL, ...) {
      stats::setNames(lapply(units, function(x) make_m(x$sample, if (grepl("rna", x$label)) 4L else 2L)), vapply(units, key, character(1)))
    }
  )
  mods <- seqout:::.read_modalities(mock_counts("GSE1"), groups, max_cells = 3L)
  expect_equal(ncol(mods$rna$X), 6L)
  expect_equal(ncol(mods$adt$X), 6L)
  expect_identical(colnames(mods$rna$X), colnames(mods$adt$X))
})

test_that("seed preserves global RNG state and reproduces subsamples", {
  skip_if_not_installed("Matrix")
  X <- Matrix::Matrix(seq_len(20), nrow = 2, ncol = 10, sparse = TRUE, dimnames = list(c("g1", "g2"), paste0("c", 1:10)))
  m <- mock_matrix(X, data.frame(row.names = colnames(X)))
  set.seed(123)
  before <- .Random.seed
  b1 <- bind_counts(list(S1 = m), max_cells = 4L, seed = 7L)
  after <- .Random.seed
  b2 <- bind_counts(list(S1 = m), max_cells = 4L, seed = 7L)
  expect_identical(before, after)
  expect_identical(colnames(b1), colnames(b2))
})

test_that("pool_counts converts Ensembl IDs by default and respects gene_names = FALSE", {
  skip_if_not_installed("Matrix")
  ids <- c("ENSG00000141510", "ENSG00000075624")
  mk <- function(cell) {
    X <- Matrix::Matrix(c(1, 2), nrow = 2, ncol = 1, sparse = TRUE, dimnames = list(ids, cell))
    var <- data.frame(symbol = c("TP53", "ACTB"), row.names = ids, stringsAsFactors = FALSE)
    mock_matrix(X, data.frame(row.names = cell), var)
  }
  parts <- list(GSE1 = mk("c1"), GSE2 = mk("c2"))
  testthat::local_mocked_bindings(
    seqout_counts = function(accession, ...) accession,
    .counts_as_seqout_matrix = function(counts, ...) parts[[counts]]
  )
  out_named <- pool_counts(c("GSE1", "GSE2"), con = NULL)
  expect_identical(rownames(out_named$X), c("TP53", "ACTB"))
  expect_identical(out_named$var$gene_id, ids)

  out_raw <- pool_counts(c("GSE1", "GSE2"), gene_names = FALSE, con = NULL)
  expect_identical(rownames(out_raw$X), ids)
})

test_that("counts_from_object preserves GC gene in cell-by-gene data.frame", {
  df <- data.frame(
    GC = c(4, 0),
    TP53 = c(1, 3),
    row.names = c("AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1")
  )
  res <- seqout:::.counts_from_object(df)
  expect_identical(rownames(res$var), c("GC", "TP53"))
  expect_equal(dim(res$X), c(2L, 2L))
})

test_that("counts_file_rows propagates platform and quick_annotation accepts seqout_matrix", {
  rows <- seqout:::.counts_file_rows("https://x/GSM1_counts.txt.gz", "GSM1", platform = "GPL24676")
  expect_identical(rows[[1]]$platform, "GPL24676")

  X <- matrix(c(10, 0, 0, 10), nrow = 2, dimnames = list(c("CD3E", "MS4A1"), c("c1", "c2")))
  m <- mock_matrix(X, data.frame(row.names = c("c1", "c2")))
  lbl <- quick_annotation(m, clusters = c("0", "1"), markers = list(T = "CD3E", B = "MS4A1"))
  expect_identical(as.character(lbl), c("T", "B"))
})

test_that(".rest_study handles empty experiment runs, paper/bams propagate 500s, disease/ontology/search validate inputs", {
  testthat::local_mocked_bindings(
    .project_of_sample = function(...) NULL,
    .quiet_api = function(...) list(runs = list()),
    .study_by_search = function(...) NULL
  )
  expect_identical(seqout:::.rest_study(rest_con(), "SRX999"), NA_character_)

  testthat::local_mocked_bindings(
    .api_get = function(con, path, ..., null_on = integer(0)) stop("HTTP 500")
  )
  expect_error(paper("34764296", con = rest_con()), "HTTP 500")
  expect_error(seqout_get("SRP1", con = rest_con())$bams, "HTTP 500")

  expect_error(disease_projects("rare", journal = "Nature", con = rest_con()), "free-text")
  expect_error(disease_projects("fatty liver disease", category = "Cancers", con = rest_con()), "curated")
  expect_error(ontology_descendants("liver", ontology = "BOGUS", con = rest_con()), "not an ontology")
  expect_error(search_investigators("liver", db = "notadb", con = rest_con()), "must be one of")
})

test_that("cohort stale offset breaks, pentimento specs preserve large counts & sc_stats, microbe_scan warning respects total, and aria2_dirs handles empty env", {
  calls <- 0L
  testthat::local_mocked_bindings(
    .api_get = function(con, path, ...) {
      calls <<- calls + 1L
      list(samples = list(list(sample = "GSM1")), total = 10L, next_offset = 0L, filters = list())
    }
  )
  out <- sample_search(tissue = "liver", limit = 5, con = rest_con())
  expect_equal(nrow(out), 1L)
  expect_equal(calls, 1L)

  expect_true(all(c("sc_stats", "sc_stats_scanned") %in% names(seqout:::.pnt_sample_spec)))
  big <- seqout:::.pnt_tibble(list(list(study_accession = "GSE1", study_cells = 3e9)), seqout:::.pnt_studies_spec)
  expect_equal(big$study_cells, 3e9)

  tbl <- tibble::tibble(accession = paste0("GSE", seq_len(200)))
  attr(tbl, "total") <- 200L
  testthat::local_mocked_bindings(.microbe_state = function(...) "found")
  expect_no_warning(seqout:::.keep_by_microbes(tbl, "none", limit = 5, con = rest_con()))
  attr(tbl, "total") <- 250L
  expect_warning(seqout:::.keep_by_microbes(tbl, "none", limit = 5, con = rest_con()), "Stopped after 200")

  withr::with_envvar(c(XDG_DATA_HOME = ""), {
    dirs <- seqout:::.aria2_dirs()
    expect_false(startsWith(dirs[2], "/seqout/"))
  })
})
