FTP <- "https://ftp.ncbi.nlm.nih.gov/geo/samples/GSM8207nnn/GSM8207499/suppl"
TRIPLET_PARTS <- c("matrix.mtx.gz", "barcodes.tsv.gz", "features.tsv.gz")

supp_file <- function(url, sample = NA_character_) {
  tibble::tibble(
    url = url, role = file_role(url), sample = sample,
    platform = NA_character_, member = NA_character_, name = basename(url)
  )
}

triplet <- function(gsm, prefix) {
  do.call(rbind, lapply(TRIPLET_PARTS, function(part) {
    supp_file(paste0(FTP, "/", prefix, "_", part), gsm)
  }))
}

group <- function(files, accession = "GSE1", assay = "rna") {
  seqout:::.group_units(files, accession, assay)
}

preferred <- function(units) Filter(function(u) isTRUE(u$preferred), units)

test_that("group builds one unit per triplet", {
  units <- group(rbind(triplet("GSM1", "GSM1_a"), triplet("GSM2", "GSM2_b")))
  expect_equal(vapply(units, function(u) u$fmt, character(1)), c("10x_mtx", "10x_mtx"))
  expect_setequal(vapply(units, function(u) u$sample, character(1)), c("GSM1", "GSM2"))
  expect_true(all(vapply(units, function(u) length(u$files) == 3L, logical(1))))
})

test_that("a cellranger-atac triplet groups on its peaks.bed", {
  names <- c("GSM1_matrix.mtx.gz", "GSM1_barcodes.tsv.gz", "GSM1_peaks.bed.gz")
  files <- do.call(rbind, lapply(paste0(FTP, "/", names), supp_file, sample = "GSM1"))
  # a peak list with no matrix beside it makes no unit
  files <- rbind(files, supp_file(paste0(FTP, "/GSM2_peaks.bed.gz"), "GSM2"))
  units <- group(files, assay = NULL)
  expect_equal(length(units), 1L)
  expect_equal(units[[1]]$fmt, "10x_mtx")
  expect_equal(length(units[[1]]$files), 3L)
})

test_that("group drops an incomplete triplet", {
  files <- triplet("GSM1", "GSM1_a")[1:2, ]
  expect_length(group(files), 0)
})

test_that("a structured format is preferred over a table, and both are kept", {
  files <- rbind(
    triplet("GSM1", "GSM1_filtered"),
    supp_file(paste0(FTP, "/GSM1_counts.csv.gz"), "GSM1")
  )
  units <- group(files)
  expect_equal(vapply(preferred(units), function(u) u$fmt, character(1)), "10x_mtx")
  expect_setequal(
    vapply(units, function(u) u$label, character(1)),
    c("GSM1:10x_mtx", "GSM1:table")
  )
})

test_that("series-level files are never auto-selected", {
  files <- rbind(
    triplet("GSM1", "GSM1_a"),
    supp_file(paste0(FTP, "/GSE1_RAW.tar")),
    supp_file(paste0(FTP, "/GSE1_counts.csv.gz"))
  )
  units <- group(files)
  expect_equal(vapply(preferred(units), function(u) u$sample, character(1)), "GSM1")
  expect_setequal(
    vapply(Filter(function(u) !u$preferred, units), function(u) u$label, character(1)),
    c("GSE1_RAW.tar", "GSE1_counts.csv.gz")
  )
})

test_that("a series-level file is selected when it is all there is", {
  units <- group(supp_file(paste0(FTP, "/GSE1_counts.csv.gz")))
  expect_length(units, 1)
  expect_true(units[[1]]$preferred)
})

test_that("metadata files attach to the units they describe", {
  files <- rbind(
    triplet("GSM1", "GSM1_a"),
    supp_file(paste0(FTP, "/GSE1_cell_metadata.csv.gz"))
  )
  units <- group(files)
  expect_length(units[[1]]$metadata_files, 1)
  expect_true(seqout:::.unit_has_metadata(units[[1]]))
})

test_that("rds and h5ad carry their own metadata, a bare table does not", {
  for (name in c("GSE1_x.rds", "GSE1_x.h5ad")) {
    unit <- group(supp_file(paste0(FTP, "/", name)))[[1]]
    expect_true(seqout:::.unit_has_metadata(unit), info = name)
  }
  unit <- group(supp_file(paste0(FTP, "/GSE1_counts.csv.gz")))[[1]]
  expect_false(seqout:::.unit_has_metadata(unit))
})

test_that("the requested assay wins when a sample ships several", {
  files <- rbind(
    supp_file(paste0(FTP, "/GSM1_adt_C001.h5ad"), "GSM1"),
    supp_file(paste0(FTP, "/GSM1_rna_C001.h5ad"), "GSM1")
  )
  expect_match(preferred(group(files, assay = "rna"))[[1]]$files[[1]]$name, "rna")
  expect_match(preferred(group(files, assay = "adt"))[[1]]$files[[1]]$name, "adt")
  expect_length(group(files, assay = "rna"), 2)
})

test_that("units of one sample get labels that tell them apart", {
  files <- rbind(
    supp_file(paste0(FTP, "/GSM1_adt_C001.h5ad"), "GSM1"),
    supp_file(paste0(FTP, "/GSM1_rna_C001.h5ad"), "GSM1")
  )
  labels <- vapply(group(files), function(u) u$label, character(1))
  expect_equal(length(unique(labels)), length(labels))
})

test_that("kind is decided on evidence", {
  barcodes <- rep(c("AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1"), 300)
  expect_equal(seqout:::.infer_kind(barcodes)$kind, "single_cell")
  expect_equal(seqout:::.infer_kind(paste0("GSM", 1000:1011))$kind, "bulk")
  expect_equal(seqout:::.infer_kind(paste0("S", 1:3))$kind, "bulk")
  expect_equal(seqout:::.infer_kind(paste0("c", 1:1000))$kind, "single_cell")
})

test_that("the Smart-seq band stays unknown rather than guessing", {
  res <- seqout:::.infer_kind(paste0("cell_", 1:384))
  expect_equal(res$kind, "unknown")
  expect_true(any(grepl("Smart-seq", res$evidence)))
})

test_that("a series sample count decides an otherwise ambiguous table", {
  obs <- sprintf("SD%03d", 1:68)
  expect_equal(seqout:::.infer_kind(obs, 87L)$kind, "bulk")
  expect_equal(seqout:::.infer_kind(obs)$kind, "unknown")
})

test_that("sample selection keeps only annotated samples that ship a unit", {
  rows <- tibble::tibble(
    sample = c("GSM1", "GSM2", "GSM3"),
    tissue = "Liver",
    cells = c(100L, NA_integer_, 900L)
  )
  m <- tibble::tibble(
    sample = c("GSM3", "GSM2", NA_character_),
    unit = c("GSM3", "GSM2:rds", "GSE1"),
    format = c("10x_mtx", "rds", "table")
  )
  out <- seqout:::.with_units(rows, m)
  expect_equal(out$sample, c("GSM3", "GSM2"))
  expect_equal(out$unit, c("GSM3", "GSM2:rds"))
  expect_equal(names(out)[1:4], c("sample", "unit", "format", "cells"))
})

test_that("RNA leads the assays whatever order the modalities were found in", {
  expect_equal(seqout:::.modal_order(c("atac", "adt", "rna")), c("rna", "adt", "atac"))
  expect_equal(seqout:::.modal_order(c("hto", "rna")), c("rna", "hto"))
})

test_that("modality names map to the assay names users expect", {
  expect_equal(seqout:::.assay_name("rna"), "RNA")
  expect_equal(seqout:::.assay_name("adt"), "ADT")
  expect_equal(seqout:::.assay_name("hto"), "HTO")
  expect_equal(seqout:::.assay_name("atac"), "ATAC")
})

test_that("feature types map to modalities, and one type alone does not split", {
  one <- mock_matrix(demo_X())
  one$var$feature_type <- rep("Gene Expression", 3)
  expect_null(seqout:::.split_feature_types(one))

  expect_null(seqout:::.split_feature_types(mock_matrix(demo_X())))

  two <- mock_matrix(demo_X())
  two$var$feature_type <- c("Gene Expression", "Peaks", "Peaks")
  parts <- seqout:::.split_feature_types(two)
  expect_equal(names(parts), c("rna", "atac"))
  expect_equal(nrow(parts$rna$X), 1L)
  expect_equal(nrow(parts$atac$X), 2L)
})

test_that("an ArrayExpress or GEA experiment lists its files from the supplementary endpoint", {
  base <- "https://ddbj.nig.ac.jp/public/ddbj_database/gea/experiment/E-GEAD-000/E-GEAD-1"
  local_mocked_bindings(
    project_samples = function(...) stop("no sample table"),
    supplementary_files = function(accession, con) {
      names <- c("E-GEAD-1.idf.txt", "E-GEAD-1.sdrf.txt", "raw_data_files.tar.gz", "pbmc.h5ad")
      data.frame(url = paste0(base, "/", names))
    }
  )
  cache <- withr::local_tempdir()
  counts <- seqout_counts("E-GEAD-1", cache_dir = cache, con = seqout_connect("api"))
  expect_equal(counts$unit, "pbmc.h5ad")
  expect_error(seqout_counts("SRP123456"), "only GEO")

  # the per-file URL answers 404, so the member comes out of the archive
  src <- withr::local_tempdir()
  dir.create(file.path(src, "processed"))
  writeLines("payload", file.path(src, "processed", "pbmc.h5ad"))
  withr::with_dir(src, utils::zip(file.path(cache, "E-GEAD-1.processed.zip"),
    "processed/pbmc.h5ad",
    flags = "-q"
  ))
  writeLines("raw", file.path(src, "a.gpr"))
  withr::with_dir(src, utils::zip(file.path(cache, "E-GEAD-1.raw.zip"), "a.gpr", flags = "-q"))
  .fetch_gea_members(counts, paste0(base, "/", c("pbmc.h5ad", "a.gpr")))
  expect_equal(readLines(file.path(cache, "pbmc.h5ad")), "payload")
  expect_equal(readLines(file.path(cache, "a.gpr")), "raw")

  # a file in neither archive is named, and nothing else is extracted for it
  expect_error(.fetch_gea_members(counts, paste0(base, "/absent.h5ad")), "neither")
  expect_setequal(list.files(cache), c("E-GEAD-1.processed.zip", "E-GEAD-1.raw.zip", "pbmc.h5ad", "a.gpr"))

  # a truncated archive is removed, so the next call downloads it again
  unlink(file.path(cache, "pbmc.h5ad"))
  writeBin(as.raw(1:10), file.path(cache, "E-GEAD-1.processed.zip"))
  expect_error(.fetch_gea_members(counts, paste0(base, "/pbmc.h5ad")), "not a complete zip")
  expect_false(file.exists(file.path(cache, "E-GEAD-1.processed.zip")))
})

test_that("pool_counts binds studies on shared genes and names the study of each cell", {
  study <- function(genes, cells, sample = NULL) {
    X <- matrix(1, length(genes), length(cells), dimnames = list(genes, cells))
    obs <- data.frame(row.names = cells, label = rep("T", length(cells)))
    obs$sample <- sample
    structure(
      list(X = X, obs = obs, var = data.frame(symbol = toupper(genes), row.names = genes), kind = "single_cell"),
      class = "seqout_matrix"
    )
  }
  parts <- list(
    GSE1 = study(c("g1", "g2", "g3"), c("a", "b"), sample = c("GSM1", "GSM2")),
    "E-MTAB-1" = study(c("g2", "g3", "g4"), "a")
  )
  local_mocked_bindings(
    seqout_counts = function(accession, cache_dir = NULL, ...) {
      # each study reads from its own directory
      expect_equal(basename(cache_dir), accession)
      accession
    },
    .counts_as_seqout_matrix = function(counts, genes = NULL, ...) .keep_genes(parts[[counts]], genes)
  )
  expect_warning(out <- pool_counts(c("GSE1", "E-MTAB-1"), cache_dir = "x", con = NULL), "do not share a feature space")
  expect_equal(rownames(out$X), c("g2", "g3"))
  expect_equal(out$obs$dataset, c("GSE1", "GSE1", "E-MTAB-1"))
  expect_equal(out$obs$sample, c("GSM1", "GSM2", NA))
  expect_equal(ncol(out$X), 3L)
  expect_named(out$obs, c("label", "sample", "dataset"))
  expect_equal(colnames(out$X), c("GSE1_a", "GSE1_b", "E-MTAB-1_a"))

  # the bind writes its keys into the column it is told, and leaves `sample` alone
  bound <- .bind_units(parts["GSE1"], labels = "run1", label = "batch")
  expect_equal(bound$obs$batch, c("run1", "run1"))
  expect_equal(bound$obs$sample, c("GSM1", "GSM2"))
  expect_error(.bind_units(parts["GSE1"], label = NA), "one column name")

  # a gene name is a row name or a value in a column of var
  one <- pool_counts(c("GSE1", "E-MTAB-1"), genes = c("G2", "g3"), join = "outer", cache_dir = "x", con = NULL)
  expect_equal(rownames(one$X), c("g2", "g3"))
  expect_equal(rownames(.keep_genes(parts$GSE1, "G1")$X), "g1")
  expect_error(.keep_genes(parts$GSE1, "nope"), "None of the requested")
})
