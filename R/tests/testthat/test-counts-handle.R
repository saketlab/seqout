# The handle keeps its own assay, apart from the units table's column.
counts_table <- function(cache_dir, n_units = 3L) {
  handle <- structure(
    list(
      accession = "GSE1", assay = "rna", feature_type = NULL,
      cache_dir = cache_dir, cache = new.env(parent = emptyenv())
    ),
    class = "seqout_counts"
  )
  out <- tibble::tibble(
    unit = paste0("GSM", seq_len(n_units)), sample = paste0("GSM", seq_len(n_units)),
    format = "tar", assay = NA_character_, preferred = TRUE
  )
  structure(out, class = c("seqout_counts", class(out)), .counts_handle = handle)
}

test_that("internals read the handle's assay, not the units column", {
  cn <- counts_table(tempdir())
  expect_length(cn$assay, 3L)
  expect_identical(seqout:::.handle(cn)$assay, "rna")
  handle <- seqout:::.handle(cn)
  expect_identical(seqout:::.handle(handle), handle)
})

test_that("a tar unit reads when the table has an assay column", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  inner <- file.path(dir, "GSM1_processed")
  dir.create(inner)
  m <- Matrix::Matrix(c(1, 0, 0, 2, 3, 0, 0, 4, 5, 0, 6, 0), nrow = 3, sparse = TRUE)
  Matrix::writeMM(m, file.path(inner, "matrix.mtx"))
  writeLines(
    paste0("AAACCTGAGAAACC", c("AT", "GC", "TT", "GG"), "-1"),
    file.path(inner, "barcodes.tsv")
  )
  writeLines(c("GeneA", "GeneB", "GeneC"), file.path(inner, "features.tsv"))
  tar_path <- file.path(dir, "GSM1_processed.tar")
  withr::with_dir(dir, utils::tar(tar_path, "GSM1_processed"))

  cn <- counts_table(withr::local_tempdir())
  unit <- list(
    label = "GSM1", fmt = "tar", sample = "GSM1",
    files = list(list(url = tar_path, role = "tar", name = basename(tar_path))),
    metadata_files = list()
  )

  out <- seqout:::.read_unit(cn, unit)
  expect_identical(dim(out$X), c(3L, 4L))

  # the cap is an argument, carried through the tar expansion, and leaves no state
  capped <- seqout:::.read_unit(cn, unit, stream_cap = 2L)
  expect_identical(dim(capped$X), c(3L, 2L))
  expect_identical(rownames(capped$obs), colnames(capped$X))
  expect_true(all(colnames(capped$X) %in% colnames(out$X)))
  expect_identical(dim(seqout:::.read_unit(cn, unit)$X), c(3L, 4L))
})

test_that("an rds unit reads when the table has an assay column", {
  dir <- withr::local_tempdir()
  X <- matrix(1:6, nrow = 3, dimnames = list(c("g1", "g2", "g3"), c("c1", "c2")))
  path <- file.path(dir, "GSM1_counts.rds")
  saveRDS(X, path)

  cn <- counts_table(dir)
  unit <- list(
    label = "GSM1", fmt = "rds", sample = "GSM1",
    files = list(list(url = path, role = "rds", name = basename(path))),
    metadata_files = list()
  )

  out <- seqout:::.read_unit(cn, unit)
  expect_identical(dim(out$X), c(3L, 2L))
})

test_that("a vector assay fails with a clear message", {
  expect_error(seqout:::.modality_rank("GSM1_rna.mtx", c(NA, NA)), "must be one modality")
  expect_error(seqout:::.pick_assay(c("RNA", "ADT"), c("rna", "adt")), "must be one modality")
})

test_that("GSE192693 tar units read end to end", {
  skip_on_cran()
  skip_if_offline()
  out <- seqout_matrix(seqout_counts("GSE192693"), sample = "GSM5761209")
  expect_gt(nrow(out$X), 20000)
  expect_gt(ncol(out$X), 10000)
})

test_that("the modalities of an .h5mu are finished as any unit is", {
  skip_if_not_installed("hdf5r")
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  cells <- paste0("AAACCTGAGAAACC", c("AT", "GC", "TT"), "-1")
  path <- file.path(dir, "GSM1_multi.h5mu")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  mod <- h5$create_group("mod")
  write_mod <- function(name, mat, genes, cells) {
    g <- mod$create_group(name)
    g[["X"]] <- t(mat)
    go <- g$create_group("obs")
    go[["_index"]] <- cells
    gv <- g$create_group("var")
    gv[["_index"]] <- genes
  }
  write_mod("rna", matrix(1:6, nrow = 3), c("G1", "G2"), cells)
  # the protein modality lacks the last cell
  write_mod("prot", matrix(c(7, 8), nrow = 2), "CD45", cells[1:2])
  h5$close_all()
  writeLines(
    c("barcode\tcelltype", paste0(cells, "\t", c("T", "B", "NK"))),
    file.path(dir, "GSM1_annotation.tsv")
  )
  unit <- list(
    label = "GSM1", fmt = "h5mu", sample = "GSM1",
    files = list(list(url = path, role = "h5mu", name = basename(path))),
    metadata_files = list(list(
      url = file.path(dir, "GSM1_annotation.tsv"), name = "GSM1_annotation.tsv"
    ))
  )

  mods <- seqout:::.read_h5mu_unit_modalities(counts_table(dir), unit)
  expect_named(mods, c("rna", "adt"))
  expect_identical(colnames(mods$rna$X), cells[1:2])
  expect_identical(colnames(mods$adt$X), cells[1:2])
  expect_identical(dim(mods$rna$X), c(2L, 2L))
  expect_equal(unname(as.matrix(mods$rna$X)), rbind(c(1, 2), c(4, 5)))
  expect_identical(mods$rna$obs$celltype, c("T", "B"))
  expect_identical(mods$rna$obs$sample, c("GSM1", "GSM1"))
  expect_identical(mods$rna$fmt, "h5mu")
  expect_identical(mods$rna$kind, "single_cell")

  one <- seqout:::.read_h5mu_unit_modalities(counts_table(dir), unit, max_cells = 1L, genes = "G2")
  expect_identical(dim(one$rna$X), c(1L, 1L))
  expect_identical(colnames(one$rna$X), colnames(one$adt$X))

  # annotated_only reaches every modality
  local_mocked_bindings(.attach_unit_metadata = function(obs, ...) {
    attr(obs, ".seqout_cell_annotated") <- seq_len(nrow(obs)) == 2L
    obs
  })
  unit$metadata_files <- list(list(url = path, role = "metadata", name = "cells.csv"))
  local_mocked_bindings(.fetch_unit = function(...) NULL)
  second <- colnames(mods$rna$X)[2]
  quiet <- seqout:::.with_progress(counts_table(dir), FALSE)
  kept <- seqout:::.read_h5mu_unit_modalities(quiet, unit, annotated_only = TRUE)
  expect_identical(lapply(kept, function(m) colnames(m$X)), list(rna = second, adt = second))
})
