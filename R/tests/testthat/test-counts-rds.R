test_that("a plain rds reads back", {
  X <- demo_X()
  path <- withr::local_tempfile(fileext = ".rds")
  saveRDS(X, path)

  expect_identical(dim(seqout:::.read_rds_object(path)), dim(X))
})

test_that("an rds gzipped a second time still reads", {
  # saveRDS() gzips already, so a submitter who gzips the result ships two
  # layers. readRDS() peels one and fails on the header underneath.
  X <- demo_X()
  inner <- withr::local_tempfile(fileext = ".rds")
  saveRDS(X, inner)
  outer <- withr::local_tempfile(fileext = ".rds.gz")
  con <- gzfile(outer, "wb")
  writeBin(readBin(inner, "raw", file.size(inner)), con)
  close(con)

  expect_error(readRDS(outer), "unknown input format")
  expect_identical(dim(seqout:::.read_rds_object(outer)), dim(X))
})

test_that("an uncompressed rds reads", {
  X <- demo_X()
  path <- withr::local_tempfile(fileext = ".rds")
  saveRDS(X, path, compress = FALSE)

  expect_identical(dim(seqout:::.read_rds_object(path)), dim(X))
})

test_that("a corrupt rds still errors", {
  path <- withr::local_tempfile(fileext = ".rds")
  writeBin(as.raw(rep(0L, 64)), path)

  expect_error(seqout:::.read_rds_object(path))
})

test_that("the double-gzipped rds in a real series reads", {
  skip_unless_live()

  counts <- counts_of("GSE139369")
  unit <- counts$unit[counts$sample %in% "GSM4138872" & counts$assay %in% "adt"][[1]]
  m <- live(seqout_matrix(counts, sample = unit))

  expect_equal(nrow(m$X), 21L)
  expect_equal(ncol(m$X), 6270L)
  expect_true(all(grepl("^BMMC_D1T1:", colnames(m$X))))
})

test_that("all_na_rows counts without densifying a sparse matrix", {
  X <- Matrix::sparseMatrix(
    i = c(1L, 1L, 2L), j = c(1L, 2L, 1L),
    x = c(NA_real_, NA_real_, 5), dims = c(3L, 2L)
  )
  # row 1 is NA in both cells, row 2 has a value, row 3 is implicit zero
  expect_equal(seqout:::.all_na_rows(X), 1L)
})

test_that("all_na_rows handles a dense matrix", {
  # column-major, so row 1 is c(1, 2) and row 2 is c(NA, NA)
  X <- matrix(c(1, NA, 2, NA), nrow = 2)
  expect_equal(seqout:::.all_na_rows(X), 1L)
  expect_equal(seqout:::.all_na_rows(matrix(NA_real_, nrow = 2, ncol = 2)), 2L)
  expect_equal(seqout:::.all_na_rows(matrix(1, nrow = 2, ncol = 2)), 0L)
})

test_that("a Seurat v5 layer gets its names back from the assay", {
  skip_if_not_installed("SeuratObject", "5.0.0")
  skip_if_not_installed("Matrix")
  m <- Matrix::Matrix(matrix(c(1, 0, 2, 0, 3, 4), 2, dimnames = list(c("G1", "G2"), c("c1", "c2", "c3"))), sparse = TRUE)
  obj <- SeuratObject::CreateSeuratObject(SeuratObject::CreateAssay5Object(counts = m))
  obj$condition <- c("a", "b", "a")
  # the layer itself carries no names
  expect_null(rownames(obj@assays$RNA@layers$counts))
  out <- seqout:::.counts_from_object(obj)
  expect_equal(rownames(out$var), c("G1", "G2"))
  expect_equal(rownames(out$X), c("c1", "c2", "c3"))
  expect_equal(out$obs$condition, c("a", "b", "a"))
  expect_equal(unname(as.matrix(out$X)), unname(t(as.matrix(m))))
})

test_that("a Seurat v3 assay still reads", {
  skip_if_not_installed("SeuratObject")
  m <- Matrix::Matrix(matrix(c(1, 0, 2, 0, 3, 4), 2, dimnames = list(c("G1", "G2"), c("c1", "c2", "c3"))), sparse = TRUE)
  obj <- SeuratObject::CreateSeuratObject(SeuratObject::CreateAssayObject(counts = m))
  out <- seqout:::.counts_from_object(obj)
  expect_equal(rownames(out$var), c("G1", "G2"))
  expect_equal(rownames(out$X), c("c1", "c2", "c3"))
})

test_that("a SingleCellExperiment reads, names taken from its annotation when it has none", {
  skip_if_not_installed("SingleCellExperiment")
  m <- Matrix::Matrix(matrix(c(1, 0, 2, 0, 3, 4), 2), sparse = TRUE)
  # DropletUtils::read10xCounts(): unnamed columns, barcodes in colData
  sce <- SingleCellExperiment::SingleCellExperiment(
    assays = list(counts = m),
    colData = data.frame(Sample = "s", Barcode = c("AAAC-1", "AAAG-1", "AAAT-1")),
    rowData = data.frame(ID = c("ENSG1", "ENSG2"), Symbol = c("A", "B"))
  )
  out <- seqout:::.counts_from_object(sce)
  expect_equal(rownames(out$X), c("AAAC-1", "AAAG-1", "AAAT-1"))
  expect_equal(rownames(out$obs), rownames(out$X))
  expect_equal(rownames(out$var), c("ENSG1", "ENSG2"))
  expect_equal(out$var$symbol, c("A", "B"))
  expect_equal(out$obs$Sample, rep("s", 3))

  dimnames(sce) <- list(c("G1", "G2"), c("c1", "c2", "c3"))
  out <- seqout:::.counts_from_object(sce)
  expect_equal(rownames(out$X), c("c1", "c2", "c3"))
  expect_equal(rownames(out$var), c("G1", "G2"))

  # a barcode that repeats across libraries names no cell
  SummarizedExperiment::colData(sce)$Barcode <- "AAAC-1"
  colnames(sce) <- NULL
  expect_equal(rownames(seqout:::.counts_from_object(sce)$X), paste0("cell", 1:3))
})

test_that("a Seurat v5 assay split by sample reads as one matrix, in meta.data order", {
  skip_if_not_installed("SeuratObject", "5.0.0")
  # also read by python/tests/test_counts.py
  obj <- readRDS(test_path("fixtures", "seurat5-split.rds"))
  expect_equal(names(obj@assays$RNA@layers), c("counts.a", "counts.b", "counts.c"))
  out <- seqout:::.counts_from_object(obj)
  expect_equal(rownames(out$X), paste0("c", 1:5))
  expect_equal(rownames(out$var), paste0("G", 1:4))
  expect_equal(out$obs$type, LETTERS[1:5])
  expect_equal(out$obs$sample, c("a", "b", "a", "b", "c"))
  expect_equal(
    unname(as.matrix(out$X)),
    rbind(c(1, 0, 2, 0), c(0, 3, 0, 4), c(5, 0, 0, 6), c(0, 7, 8, 0), c(9, 0, 0, 1))
  )
})

test_that("split layers that kept different features are bound on the union", {
  skip_if_not_installed("SeuratObject", "5.0.0")
  obj <- readRDS(test_path("fixtures", "seurat5-split.rds"))
  assay <- obj@assays$RNA
  # sample b's layer without G4
  assay@layers$counts.b <- assay@layers$counts.b[1:3, ]
  assay@features[, "counts.b"] <- c(TRUE, TRUE, TRUE, FALSE)
  m <- seqout:::.seurat_counts(assay)
  expect_equal(dim(m), c(4L, 5L))
  expect_equal(unname(m["G4", ]), c(0, 0, 6, 0, 1))
  expect_equal(unname(m["G2", ]), c(0, 3, 0, 7, 0))
})

test_that("RData workspaces, DGEList, EList, and bz2/xz rds files read cleanly", {
  skip_if_not_installed("Matrix")
  dense <- matrix(
    c(10, 0, 3, 4, 5, 6),
    nrow = 3, ncol = 2,
    dimnames = list(c("G1", "G2", "G3"), c("S1", "S2"))
  )
  samples_df <- data.frame(
    condition = c("ctrl", "treat"), row.names = c("S1", "S2")
  )

  # Multi-object .RData workspace pairs counts matrix with companion sample data.frame
  rdata_path <- withr::local_tempfile(fileext = ".RData")
  save(dense, samples_df, file = rdata_path)
  out_ws <- seqout:::.read_rds(rdata_path)
  expect_equal(unname(as.matrix(out_ws$X)), rbind(c(10, 0, 3), c(4, 5, 6)))
  expect_equal(out_ws$obs$condition, c("ctrl", "treat"))
  expect_equal(rownames(out_ws$var), c("G1", "G2", "G3"))

  # Double-gzipped .RData.gz
  rdata_gz <- withr::local_tempfile(fileext = ".RData.gz")
  con_gz <- gzfile(rdata_gz, "wb")
  writeBin(readBin(rdata_path, "raw", file.size(rdata_path)), con_gz)
  close(con_gz)
  expect_equal(unname(as.matrix(seqout:::.read_rds(rdata_gz)$X)), rbind(c(10, 0, 3), c(4, 5, 6)))

  # edgeR DGEList inside .rda
  dgelist <- structure(
    list(
      counts = dense,
      samples = samples_df,
      genes = data.frame(symbol = c("A", "B", "C"), row.names = c("G1", "G2", "G3"))
    ),
    class = "DGEList"
  )
  rda_dge <- withr::local_tempfile(fileext = ".rda")
  save(dgelist, file = rda_dge)
  out_dge <- seqout:::.read_rds(rda_dge)
  expect_equal(out_dge$obs$condition, c("ctrl", "treat"))
  expect_equal(out_dge$var$symbol, c("A", "B", "C"))

  # limma EList inside .rds
  elist <- structure(list(E = dense, targets = samples_df), class = "EList")
  rds_elist <- withr::local_tempfile(fileext = ".rds")
  saveRDS(elist, rds_elist)
  out_el <- seqout:::.read_rds(rds_elist)
  expect_equal(out_el$obs$condition, c("ctrl", "treat"))

  # .rds compressed with bzip2 and xz
  plain_rds <- withr::local_tempfile(fileext = ".rds")
  saveRDS(dense, plain_rds, compress = FALSE)
  raw_bytes <- readBin(plain_rds, "raw", file.size(plain_rds))
  bz_path <- withr::local_tempfile(fileext = ".rds.bz2")
  con_bz <- bzfile(bz_path, "wb")
  writeBin(raw_bytes, con_bz)
  close(con_bz)
  xz_path <- withr::local_tempfile(fileext = ".rds.xz")
  con_xz <- xzfile(xz_path, "wb")
  writeBin(raw_bytes, con_xz)
  close(con_xz)
  expect_equal(dim(seqout:::.read_rds(bz_path)$X), c(2L, 3L))
  expect_equal(dim(seqout:::.read_rds(xz_path)$X), c(2L, 3L))
})

test_that("real deposited .RData.gz and .rda.gz series read into Seurat and SCE", {
  skip_unless_live()
  skip_if_not_installed("SingleCellExperiment")

  # GSE223674: edgeR DGEList deposited as GSE223674_edgeRData.RData.gz
  sce_dge <- live(seqout_sce("GSE223674", progress = FALSE))
  expect_s4_class(sce_dge, "SingleCellExperiment")
  expect_gte(ncol(sce_dge), 4L)
  expect_gt(nrow(sce_dge), 10000L)
  expect_gte(ncol(SummarizedExperiment::colData(sce_dge)), 1L)

  # GSE206437: RangedSummarizedExperiment deposited as GSE206437_rse_cds_by_gene.rda.gz
  sce_rse <- live(seqout_sce("GSE206437", progress = FALSE))
  expect_s4_class(sce_rse, "SingleCellExperiment")
  expect_gte(ncol(sce_rse), 4L)
  expect_gt(nrow(sce_rse), 10000L)
})
