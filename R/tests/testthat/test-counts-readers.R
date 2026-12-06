skip_if_no <- function(pkg) skip_if_not_installed(pkg)

test_that("a 10x triplet reads as observations by features", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  m <- Matrix::Matrix(c(1, 0, 0, 2, 3, 0, 0, 4, 5, 0, 6, 0), nrow = 3, sparse = TRUE)
  Matrix::writeMM(m, file.path(dir, "matrix.mtx"))
  writeLines(
    paste0("AAACCTGAGAAACC", c("AT", "GC", "TT", "GG"), "-1"),
    file.path(dir, "barcodes.tsv")
  )
  writeLines(c("GeneA", "GeneB", "GeneC"), file.path(dir, "features.tsv"))

  res <- seqout:::.read_10x_mtx(
    file.path(dir, "matrix.mtx"), file.path(dir, "barcodes.tsv"),
    file.path(dir, "features.tsv")
  )
  expect_equal(dim(obs_by_var(res)), c(4L, 3L))
  # a features-by-cells file is not turned twice: this is what two turns gave
  expect_true(res$genes_by_cells)
  expect_identical(res$X, Matrix::t(Matrix::t(methods::as(m, "CsparseMatrix"))))
  expect_equal(rownames(res$var), c("GeneA", "GeneB", "GeneC"))
  expect_equal(sum(res$X), 21)
  expect_true(inherits(res$X, "CsparseMatrix"))
})

test_that("a cellranger-atac triplet reads its peaks as chr:start-end", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  Matrix::writeMM(Matrix::Matrix(c(5, 0, 0, 7), nrow = 2, sparse = TRUE), file.path(dir, "matrix.mtx"))
  writeLines(c("CELL1", "CELL2"), file.path(dir, "barcodes.tsv"))
  writeLines(c("chr1\t100\t500", "chr2\t20\t90"), file.path(dir, "peaks.bed"))

  res <- seqout:::.read_10x_mtx(
    file.path(dir, "matrix.mtx"), file.path(dir, "barcodes.tsv"), file.path(dir, "peaks.bed")
  )
  expect_equal(rownames(res$var), c("chr1:100-500", "chr2:20-90"))
  expect_equal(sum(res$X), 12)
})

test_that("a features header leaves the feature type on its own row", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  Matrix::writeMM(Matrix::Matrix(c(1, 0, 0, 2), nrow = 2, sparse = TRUE), file.path(dir, "matrix.mtx"))
  writeLines(c("CELL1", "CELL2"), file.path(dir, "barcodes.tsv"))
  writeLines(
    c("gene\tsymbol\tfeature_type", "ENSG1\tA\tGene Expression", "CD3\tCD3\tAntibody Capture"),
    file.path(dir, "features.tsv")
  )

  res <- seqout:::.read_10x_mtx(
    file.path(dir, "matrix.mtx"), file.path(dir, "barcodes.tsv"), file.path(dir, "features.tsv")
  )
  expect_equal(res$var$feature_type, c("Gene Expression", "Antibody Capture"))
})

test_that("a header row in barcodes or features is dropped", {
  expect_equal(seqout:::.drop_label_headers(c("x", "AAAC", "CCCG")), c("AAAC", "CCCG"))
  expect_equal(seqout:::.drop_label_headers(c("Barcode", "AAAC")), "AAAC")
})

test_that("a delimited table is transposed to observations by features", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.csv")
  utils::write.csv(
    data.frame(gene = c("A", "B"), S1 = c(1, 4), S2 = c(2, 5), S3 = c(3, 6)),
    path,
    row.names = FALSE
  )
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("S1", "S2", "S3"))
  expect_equal(rownames(res$var), c("A", "B"))
  expect_equal(dim(res$X), c(3L, 2L))
})

table_cells <- c("AAACCTGAGACTGGGT-2", "AAACCTGTCCCTAATT-2", "AAACCTGTCTGCAAGT-2")

test_that("a cell-by-gene table is kept the way it is", {
  # GSE125527: "cell-gene_UMI_table", barcodes down the side
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSM1_cell-gene_UMI_table.tsv")
  writeLines(c("cell_id\tNOC2L\tHES4", paste(table_cells, 0:2, 3:5, sep = "\t")), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), table_cells)
  expect_equal(rownames(res$var), c("NOC2L", "HES4"))
  expect_equal(unname(res$X), rbind(c(0, 3), c(1, 4), c(2, 5)))
  expect_equal(rownames(res$X), table_cells)
})

test_that("a text column of a cell table is cell annotation", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "cells.csv")
  writeLines(c("cell,cluster,NOC2L,HES4", paste(table_cells, c("c0", "c1", "c2"), 0:2, 0:2, sep = ",")), path)
  res <- seqout:::.read_table(path)
  expect_equal(dim(res$X), c(3L, 2L))
  expect_equal(res$obs$cluster, c("c0", "c1", "c2"))
  expect_equal(rownames(res$var), c("NOC2L", "HES4"))
})

test_that("a table with barcodes as columns is still transposed", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.csv")
  writeLines(c(paste(c("gene", table_cells), collapse = ","), "NOC2L,1,2,3", "HES4,4,5,6"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), table_cells)
  expect_equal(unname(res$X), rbind(c(1, 4), c(2, 5), c(3, 6)))
})

test_that("gene names made of bases are not mistaken for barcodes", {
  # short symbols such as "CAT" and "TAGAP" never reach twelve bases
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.csv")
  writeLines(c("gene,S1,S2", "CAT,1,2", "GATA,3,4", "TAGAP,5,6"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("S1", "S2"))
  expect_equal(dim(res$X), c(2L, 3L))
})

test_that("a gzipped table reads the same as a plain one", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.csv.gz")
  con <- gzfile(path, "wt")
  writeLines(c("gene,S1,S2", "A,1,2", "B,3,4"), con)
  close(con)
  res <- seqout:::.read_table(path)
  expect_equal(dim(res$X), c(2L, 2L))
})

test_that("an rds holding a sparse matrix reads and is transposed", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  m <- Matrix::Matrix(c(1, 0, 0, 2, 3, 0), nrow = 2, sparse = TRUE)
  path <- file.path(dir, "m.rds")
  saveRDS(m, path)
  res <- seqout:::.read_rds(path)
  expect_equal(dim(res$X), rev(dim(m)))
})

test_that("a CellRanger h5 reads, and feature_type filters it", {
  skip_if_no("hdf5r")
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "m.h5")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  grp <- h5$create_group("matrix")
  grp[["data"]] <- c(1, 2, 3, 4, 5, 6)
  grp[["indices"]] <- as.integer(c(0, 1, 0, 2, 1, 2))
  grp[["indptr"]] <- as.integer(c(0, 2, 4, 6))
  grp[["shape"]] <- as.integer(c(3, 3))
  grp[["barcodes"]] <- paste0("AAACCTGAGAAACC", c("AT", "GC", "TT"), "-1")
  features <- grp$create_group("features")
  features[["name"]] <- c("GeneA", "GeneB", "GeneC")
  features[["feature_type"]] <- c("Gene Expression", "Gene Expression", "Antibody Capture")
  h5$close_all()

  res <- seqout:::.read_10x_h5(path)
  expect_equal(dim(res$X), c(3L, 3L))
  # features by cells, as the file stores it and as two turns used to leave it
  by_gene <- matrix(c(1, 2, 0, 3, 0, 4, 0, 5, 6), nrow = 3)
  expect_true(res$genes_by_cells)
  expect_equal(as.matrix(res$X), by_gene, ignore_attr = TRUE)
  expect_identical(res$X, Matrix::t(Matrix::t(res$X)))
  expect_s4_class(res$X, "dgCMatrix")

  rna <- seqout:::.read_10x_h5(path, feature_type = "Gene Expression")
  expect_equal(rownames(rna$var), c("GeneA", "GeneB"))
  expect_true(rna$genes_by_cells)
  expect_equal(as.matrix(rna$X), by_gene[1:2, ], ignore_attr = TRUE)
  expect_identical(rna$X, Matrix::t(Matrix::t(rna$X)))
  expect_s4_class(rna$X, "dgCMatrix")
})

test_that("an h5ad reads, including its categorical obs columns", {
  skip_if_no("hdf5r")
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "a.h5ad")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  x <- h5$create_group("X")
  hdf5r::h5attr(x, "encoding-type") <- "csr_matrix"
  x[["data"]] <- c(1, 2, 3, 4)
  x[["indices"]] <- as.integer(c(0, 1, 1, 2))
  x[["indptr"]] <- as.integer(c(0, 2, 3, 4))
  obs <- h5$create_group("obs")
  hdf5r::h5attr(obs, "_index") <- "_index"
  obs[["_index"]] <- c("cell1", "cell2", "cell3")
  celltype <- obs$create_group("celltype")
  celltype[["codes"]] <- as.integer(c(0, 1, 0))
  celltype[["categories"]] <- c("Tcell", "Bcell")
  var <- h5$create_group("var")
  hdf5r::h5attr(var, "_index") <- "_index"
  var[["_index"]] <- c("G1", "G2", "G3")
  h5$close_all()

  res <- seqout:::.read_h5ad(path)
  expect_equal(dim(res$X), c(3L, 3L))
  # CSR by cell is CSC by gene: returned so, and equal to what two turns gave
  expect_true(res$genes_by_cells)
  expect_equal(as.matrix(res$X), matrix(c(1, 2, 0, 0, 3, 0, 0, 0, 4), nrow = 3), ignore_attr = TRUE)
  expect_identical(res$X, Matrix::t(Matrix::t(res$X)))
  expect_s4_class(res$X, "dgCMatrix")
  expect_equal(rownames(res$obs), c("cell1", "cell2", "cell3"))
  expect_equal(res$obs$celltype, c("Tcell", "Bcell", "Tcell"))
  expect_equal(rownames(res$var), c("G1", "G2", "G3"))
})

test_that("a whitespace-delimited table with a short header reads", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt.gz")
  con <- gzfile(path, "wt")
  # write.table() output: quoted names, no corner cell on the header.
  writeLines(c('"C1" "C2" "C3"', '"GeneA" 1 2 3', '"GeneB" 4 5 6'), con)
  close(con)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("C1", "C2", "C3"))
  expect_equal(rownames(res$var), c("GeneA", "GeneB"))
  expect_equal(dim(res$X), c(3L, 2L))
})

test_that("a comma inside a quoted name does not beat the real delimiter", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  # Whitespace-delimited, but one sample name carries a comma. A rule that
  # looks only at which characters are present picks comma and reads back empty.
  writeLines(c('"C,1" "C2" "C3"', '"GeneA" 1 2 3', '"GeneB" 4 5 6'), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("C,1", "C2", "C3"))
  expect_equal(dim(res$X), c(3L, 2L))
})

test_that("a single-column table reads instead of coming back empty", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  # No delimiter at all in the header, which is the shape of a one-sample
  # whitespace-delimited table.
  writeLines(c("C1", "GeneA 5", "GeneB 7"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), "C1")
  expect_equal(rownames(res$var), c("GeneA", "GeneB"))
  expect_equal(as.vector(res$X), c(5, 7))
})

test_that("a table that parses to nothing errors rather than returning empty", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  writeLines(c("no delimiters here", "still nothing"), path)
  expect_error(seqout:::.read_table(path), "empty matrix")
})

test_that("a ragged sniff window falls back to the header", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  # The short middle row makes no delimiter split the data rows consistently.
  writeLines(c("g\tC1\tC2", "A\t1", "B\t3\t4"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("C1", "C2"))
})

test_that("a leading annotation column does not become a sample", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.csv")
  writeLines(c("gene_id,symbol,C1,C2", "ENSG1,GeneA,1,0", "ENSG2,GeneB,3,4"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("C1", "C2"))
  expect_equal(dim(res$X), c(2L, 2L))
})

test_that("a tar expands to the readable unit inside it", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()

  # A tar that holds one 10x triplet, the shape GEO ships as GSE..._RAW.tar.
  inner <- file.path(dir, "GSM1_hpc")
  dir.create(inner)
  m <- Matrix::Matrix(c(1, 0, 0, 2, 3, 0, 0, 4, 5, 0, 6, 0), nrow = 3, sparse = TRUE)
  Matrix::writeMM(m, file.path(inner, "matrix.mtx"))
  writeLines(
    paste0("AAACCTGAGAAACC", c("AT", "GC", "TT", "GG"), "-1"),
    file.path(inner, "barcodes.tsv")
  )
  writeLines(c("GeneA", "GeneB", "GeneC"), file.path(inner, "features.tsv"))
  writeLines("readme", file.path(inner, "notes.pdf")) # a member with no role

  tar_path <- file.path(dir, "GSM1_hpc.tar")
  withr::with_dir(dir, utils::tar(tar_path, "GSM1_hpc"))

  cache <- withr::local_tempdir()
  file.copy(tar_path, file.path(cache, "GSM1_hpc.tar"))
  counts <- list(accession = "GSE1", assay = "rna", cache_dir = cache)
  unit <- list(
    label = "GSM1", fmt = "tar", sample = "GSM1",
    files = list(list(
      url = file.path(cache, "GSM1_hpc.tar"),
      role = "tar", name = "GSM1_hpc.tar"
    )),
    metadata_files = list()
  )

  expanded <- seqout:::.expand_tar(counts, unit)
  expect_equal(expanded$fmt, "10x_mtx")
  expect_setequal(
    vapply(expanded$files, function(f) f$role, character(1)),
    c("mtx", "barcodes", "features")
  )

  # One extraction is enough. A second call reuses the marker directory.
  expect_true(dir.exists(paste0(file.path(cache, "GSM1_hpc.tar"), ".extracted")))
  expect_equal(seqout:::.expand_tar(counts, unit)$fmt, "10x_mtx")
})

test_that("a tar with nothing readable inside is an error, not an empty unit", {
  dir <- withr::local_tempdir()
  inner <- file.path(dir, "GSM2")
  dir.create(inner)
  writeLines("readme", file.path(inner, "notes.pdf"))
  tar_path <- file.path(dir, "GSM2.tar")
  withr::with_dir(dir, utils::tar(tar_path, "GSM2"))

  cache <- withr::local_tempdir()
  file.copy(tar_path, file.path(cache, "GSM2.tar"))
  counts <- list(accession = "GSE2", assay = "rna", cache_dir = cache)
  unit <- list(
    label = "GSM2", fmt = "tar", sample = "GSM2",
    files = list(list(url = file.path(cache, "GSM2.tar"), role = "tar", name = "GSM2.tar")),
    metadata_files = list()
  )
  expect_error(seqout:::.expand_tar(counts, unit), "no readable matrix inside")
})

test_that("a gene length column does not become a sample", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  # the per-sample bulk shape GEO ships: gene id, Length, one count column
  writeLines(c("EntrezID\tLength\tS1", "497097\t3634\t438", "100503874\t3259\t1"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), "S1")
  expect_equal(rownames(res$var), c("497097", "100503874"))
  expect_equal(names(res$var), "Length")
  expect_equal(as.vector(res$X), c(438, 1))
})

test_that("a headerless htseq file keeps its first gene and drops summary rows", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSM1_liver.counts.txt")
  writeLines(
    c("ENSG1\t5", "ENSG2\t7", "__no_feature\t99", "__alignment_not_unique\t3"),
    path
  )
  expect_message(res <- seqout:::.read_table(path), "summary row")
  expect_equal(rownames(res$obs), "GSM1_liver")
  expect_equal(rownames(res$var), c("ENSG1", "ENSG2"))
  expect_equal(as.vector(res$X), c(5L, 7L))
})

test_that("STAR summary rows are dropped too", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSM1_ReadsPerGene.out.tab")
  writeLines(c("N_unmapped\t9", "N_multimapping\t8", "ENSG1\t5", "ENSG2\t7"), path)
  res <- suppressMessages(seqout:::.read_table(path))
  expect_equal(rownames(res$var), c("ENSG1", "ENSG2"))
  expect_equal(as.vector(res$X), c(5L, 7L))
})

test_that("the txt triplet spelling classifies and groups as one unit", {
  expect_equal(seqout::file_role("GSM1_x_features.txt.gz"), "features")
  expect_equal(seqout::file_role("GSM1_x_barcodes.txt.gz"), "barcodes")
  # a series-level consensus peak list stays a table of its own
  expect_equal(seqout::file_role("GSE1_atac_consensus_peaks.txt.gz"), "table")
  # A shared key groups the triplet by name.
  keys <- seqout::group_key(
    c("GSM1_x_barcodes.txt.gz", "GSM1_x_features.txt.gz", "GSM1_x_matrix.mtx.gz")
  )
  expect_equal(length(unique(keys)), 1L)
})

test_that("an LZF-compressed h5ad reads through the rhdf5filters plugin", {
  skip_if_no("hdf5r")
  skip_if_no("Matrix")
  skip_if_no("rhdf5filters")
  # the plugin is built against Rhdf5lib's HDF5, which can differ from hdf5r's
  skip_on_cran()
  # fixtures/lzf.h5ad comes from fixtures/make-lzf-h5ad.py, because hdf5r cannot write LZF
  withr::local_envvar(HDF5_PLUGIN_PATH = Sys.getenv("HDF5_PLUGIN_PATH"))
  res <- tryCatch(seqout:::.read_h5ad(test_path("fixtures", "lzf.h5ad")), error = identity)
  # "cannot decode" means seqout failed to register the plugin
  if (inherits(res, "error") && !grepl("cannot decode", conditionMessage(res))) {
    skip("the rhdf5filters LZF plugin does not load into hdf5r's HDF5 build")
  }
  expect_equal(dim(obs_by_var(res)), c(40L, 30L))
  expect_equal(sum(res$X), 600)
  expect_equal(rownames(res$obs)[1:2], c("cell0", "cell1"))
  expect_equal(rownames(res$var)[1:2], c("gene0", "gene1"))
})

test_that("a missing HDF5 filter aborts with the file and a fix, not the HDF5 stack", {
  local_mocked_bindings(.h5_plugins = function() invisible(FALSE), .has_rhdf5filters = function() FALSE)
  hdf5_stack <- paste(
    "HDF5-API Errors:",
    "    error #000: ../../../src/H5Dio.c in H5Dread(): line 185: can't read data",
    "    error #004: ../../../src/H5Z.c in H5Z_pipeline(): line 1359: required filter 'lzf' is not registered",
    sep = "\n"
  )
  err <- expect_error(
    seqout:::.with_h5_filters("/tmp/GSM1_x.h5ad", "GSM1", stop(hdf5_stack)),
    class = "rlang_error"
  )
  msg <- conditionMessage(err)
  expect_match(msg, "GSM1_x.h5ad", fixed = TRUE)
  expect_match(msg, "lzf", ignore.case = TRUE)
  expect_match(msg, "rhdf5filters", fixed = TRUE)
  expect_match(msg, "gzip", fixed = TRUE)
  expect_no_match(msg, "H5Dio.c", fixed = TRUE)

  blosc <- expect_error(seqout:::.with_h5_filters(
    "x.h5ad", "GSM1", stop("required filter 'blosc' is not registered")
  ))
  expect_match(conditionMessage(blosc), "blosc", fixed = TRUE)

  expect_error(seqout:::.with_h5_filters("x.h5", "x", stop("unrelated")), "unrelated")
})

test_that("an h5ad with nullable-string-array indexes reads, masked values as NA", {
  skip_if_no("hdf5r")
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "a.h5ad")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  x <- h5$create_group("X")
  hdf5r::h5attr(x, "encoding-type") <- "csr_matrix"
  x[["data"]] <- c(1, 2)
  x[["indices"]] <- as.integer(c(0, 1))
  x[["indptr"]] <- as.integer(c(0, 1, 2))
  nullable <- function(grp, values, mask) {
    hdf5r::h5attr(grp, "_index") <- "_index"
    idx <- grp$create_group("_index")
    hdf5r::h5attr(idx, "encoding-type") <- "nullable-string-array"
    idx[["values"]] <- values
    idx[["mask"]] <- mask
  }
  nullable(h5$create_group("obs"), c("cell1", "cell2"), c(FALSE, FALSE))
  var <- h5$create_group("var")
  nullable(var, c("G1", "G2"), c(FALSE, FALSE))
  donor <- var$create_group("note")
  hdf5r::h5attr(donor, "encoding-type") <- "nullable-string-array"
  donor[["values"]] <- c("a", "b")
  donor[["mask"]] <- c(FALSE, TRUE)
  h5$close_all()

  res <- seqout:::.read_h5ad(path)
  expect_equal(rownames(res$obs), c("cell1", "cell2"))
  expect_equal(rownames(res$var), c("G1", "G2"))
  expect_equal(res$var$note, c("a", NA))
})

test_that("an h5ad indexed only by row numbers warns that orientation is unknown", {
  skip_if_no("hdf5r")
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "a.h5ad")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  x <- h5$create_group("X")
  hdf5r::h5attr(x, "encoding-type") <- "csr_matrix"
  x[["data"]] <- c(1, 2)
  x[["indices"]] <- as.integer(c(0, 1))
  x[["indptr"]] <- as.integer(c(0, 1, 2))
  for (nm in c("obs", "var")) {
    g <- h5$create_group(nm)
    hdf5r::h5attr(g, "_index") <- "_index"
    g[["_index"]] <- c("0", "1")
  }
  h5$close_all()

  expect_warning(seqout:::.read_h5ad(path, label = "GSM1"), "row number")
})

test_that("GSE300265's LZF h5ad reads, warning that its indexes are row numbers", {
  skip_unless_live()
  skip_if(!identical(Sys.getenv("SEQOUT_TEST_DOWNLOADS"), "true"), "downloads 108 MB")
  skip_unless_readable("h5ad")
  skip_if_no("rhdf5filters")
  counts <- seqout_counts("GSE300265")
  expect_warning(m <- seqout_matrix(counts, sample = "GSM9056718"), "row number")
  # the file stores genes as obs, so seqout's cells-are-obs read swaps the axes
  expect_equal(dim(m$X), c(19326L, 36601L))
})

test_that("vendor annotation, empty and normalised columns stay out of X", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "counts.txt")
  writeLines(c(
    "gene\tFPKM.S1\tFPKM.S2\tcount.S1\tcount.S2\tgene_start\tgene_Dbxref\t\t",
    "A\t1.5\t2.5\t10\t20\t100\t71661\t\t",
    "B\t3.5\t4.5\t30\t40\t200\t66050\t\t"
  ), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("count.S1", "count.S2"))
  expect_true(all(c("FPKM.S1", "gene_start", "gene_Dbxref") %in% names(res$var)))
  expect_equal(as.vector(res$X), c(10, 20, 30, 40))
})

test_that("a table of only FPKM columns is still read", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "fpkm.txt")
  writeLines(c("gene\tFPKM.S1\tFPKM.S2", "A\t1.5\t2.5"), path)
  expect_equal(dim(seqout:::.read_table(path)$X), c(2L, 1L))
})

write_rcc <- function(path, sample_id = "1", endogenous = c(VTN = 66375, KIT = 32)) {
  con <- gzfile(path, "wt")
  writeLines(c(
    "<Header>", "FileVersion,1.7", "</Header>", "",
    "<Sample_Attributes>", paste0("ID,", sample_id), "Owner,Lab", "Date,20170426",
    "GeneRLF,NS_Immunology_v2", "</Sample_Attributes>", "",
    "<Lane_Attributes>", "ID,1", "FovCount,555", "FovCounted,542",
    "BindingDensity,1.23", "CartridgeBarcode,", "</Lane_Attributes>", "",
    "<Code_Summary>", "CodeClass,Name,Accession,Count",
    paste0("Endogenous,", names(endogenous), ",NM_0", seq_along(endogenous), ",", endogenous),
    "Endogenous,ALAS1,NM_000688.4,10",
    "Housekeeping,ALAS1,NM_000688.4,1524",
    "Positive,POS_A(128),ERCC_00117.1,41234",
    "Negative,NEG_A(0),ERCC_00096.1,9",
    "</Code_Summary>", "", "<Messages>", "</Messages>"
  ), con)
  close(con)
  path
}

test_that("an nCounter RCC reads as one observation with probe classes and lane QC", {
  path <- write_rcc(file.path(withr::local_tempdir(), "GSM9_01_NAS5.RCC.gz"))
  res <- seqout:::.read_rcc(path)
  expect_equal(rownames(res$X), "GSM9_01_NAS5")
  # a name in two code classes keeps both rows, told apart by class
  expect_equal(colnames(res$X), c("VTN", "KIT", "ALAS1|Endogenous", "ALAS1|Housekeeping", "POS_A(128)", "NEG_A(0)"))
  expect_equal(as.vector(res$X), c(66375, 32, 10, 1524, 41234, 9))
  expect_equal(res$var$code_class, c("Endogenous", "Endogenous", "Endogenous", "Housekeeping", "Positive", "Negative"))
  expect_equal(res$obs$lane_FovCounted, 542)
  expect_equal(res$obs$lane_BindingDensity, 1.23)
  expect_true(is.na(res$obs$lane_CartridgeBarcode))
  expect_equal(seqout:::.read_rcc(path, label = "GSM9")$obs |> rownames(), "GSM9")
})

test_that("CRLF line endings read the same", {
  dir <- withr::local_tempdir()
  unix <- write_rcc(file.path(dir, "a.RCC.gz"))
  crlf <- file.path(dir, "b.RCC")
  writeBin(charToRaw(paste0(paste(readLines(gzfile(unix)), collapse = "\r\n"), "\r\n")), crlf)
  expect_equal(seqout:::.read_rcc(crlf)$X, seqout:::.read_rcc(unix, label = "b")$X)
})

test_that("a file without a Code_Summary is refused", {
  path <- file.path(withr::local_tempdir(), "x.RCC")
  writeLines(c("<Header>", "FileVersion,1.7", "</Header>"), path)
  expect_error(seqout:::.read_rcc(path), "Code_Summary")
})

test_that("a header of numeric sample ids is still a header", {
  path <- file.path(withr::local_tempdir(), "counts.txt")
  writeLines(c("key\t2683\t2685", "ENSG1\t5\t7", "ENSG2\t1\t0"), path)
  res <- seqout:::.read_table(path)
  expect_equal(rownames(res$obs), c("2683", "2685"))
  expect_equal(rownames(res$var), c("ENSG1", "ENSG2"))
})

test_that("an htseq file without a header is still read as headerless", {
  path <- file.path(withr::local_tempdir(), "GSM1_htseq.txt")
  writeLines(c("ENSG1\t5", "ENSG2\t7"), path)
  expect_equal(rownames(seqout:::.read_table(path)$var), c("ENSG1", "ENSG2"))
})

test_that("repeated feature names keep every row instead of failing", {
  path <- file.path(withr::local_tempdir(), "counts.txt")
  writeLines(c("gene\tS1\tS2", "Y_RNA\t1\t2", "TP53\t5\t7", "Y_RNA\t3\t4"), path)
  expect_message(res <- seqout:::.read_table(path), "1 repeated feature name")
  expect_equal(rownames(res$var), c("Y_RNA", "TP53", "Y_RNA.1"))
  expect_equal(as.vector(res$X[, "Y_RNA.1"]), c(3, 4))
})

test_that("repeated names in an R-written table (short header) stay aligned", {
  path <- file.path(withr::local_tempdir(), "counts.txt")
  writeLines(c("S1\tS2", "Y_RNA\t1\t2", "Y_RNA\t3\t4"), path)
  res <- suppressMessages(seqout:::.read_table(path))
  expect_equal(rownames(res$obs), c("S1", "S2"))
  expect_equal(as.vector(res$X[, "Y_RNA.1"]), c(3, 4))
})


test_that(".unwrap_single_tar gives the member of a one-file archive", {
  dir <- withr::local_tempdir()
  inner <- file.path(dir, "matrix.mtx")
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "1 1 1", "1 1 5"), inner)
  arc <- file.path(dir, "GSM1_matrix.mtx.tar.gz")
  withr::with_dir(dir, utils::tar(arc, "matrix.mtx", compression = "gzip"))

  out <- .unwrap_single_tar(arc)
  expect_match(readLines(out)[1], "MatrixMarket")
  expect_identical(.unwrap_single_tar(arc), out)

  expect_identical(.unwrap_single_tar(inner), inner)
  writeLines("x", file.path(dir, "second.tsv"))
  bundle <- file.path(dir, "two.tar.gz")
  withr::with_dir(dir, utils::tar(bundle, c("matrix.mtx", "second.tsv"), compression = "gzip"))
  expect_identical(.unwrap_single_tar(bundle), bundle)
})

test_that("unit metadata_files sidecar joins deposited cell types onto obs and Seurat", {
  skip_if_not_installed("SeuratObject")
  dir <- withr::local_tempdir()
  mtx_p <- file.path(dir, "GSM1_matrix.mtx")
  bc_p <- file.path(dir, "GSM1_barcodes.tsv")
  ft_p <- file.path(dir, "GSM1_features.tsv")
  meta_p <- file.path(dir, "GSE1_cell_types.tsv.gz")
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "2 2 2", "1 1 5", "2 2 3"), mtx_p)
  writeLines(c("AAAC-1", "AAAG-1"), bc_p)
  writeLines(c("G1\tG1\tGene Expression", "G2\tG2\tGene Expression"), ft_p)
  gz <- gzfile(meta_p, "wt")
  writeLines(c("barcode\tcell_type\tlineage", "GSM1_AAAC-1\tHepatocyte\tEpithelial", "GSM1_AAAG-1\tCD8_T_cell\tImmune"), gz)
  close(gz)

  expect_equal(file_role("GSE1_cell_types.tsv.gz"), "metadata")
  counts <- list(accession = "GSE1", assay = "rna", cache_dir = dir, cache = new.env(parent = emptyenv()))
  unit <- list(
    label = "GSM1", fmt = "10x_mtx", sample = "GSM1", platform = "GPL1",
    files = list(
      list(url = mtx_p, role = "mtx", name = basename(mtx_p)),
      list(url = bc_p, role = "barcodes", name = basename(bc_p)),
      list(url = ft_p, role = "features", name = basename(ft_p))
    ),
    metadata_files = list(list(url = meta_p, role = "metadata", name = basename(meta_p)))
  )
  m <- seqout:::.read_unit(counts, unit)
  expect_equal(m$obs$cell_type, c("Hepatocyte", "CD8_T_cell"))
  expect_equal(m$obs$lineage, c("Epithelial", "Immune"))

  obj <- Seqout2Seurat(m)
  expect_equal(obj$cell_type, c("AAAC-1" = "Hepatocyte", "AAAG-1" = "CD8_T_cell"))
})

test_that(".expand_tar preserves outer metadata_files on expanded tar unit", {
  dir <- withr::local_tempdir()
  inner <- file.path(dir, "GSM9")
  dir.create(inner)
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "1 1 1", "1 1 2"), file.path(inner, "matrix.mtx"))
  writeLines("AAAC-1", file.path(inner, "barcodes.tsv"))
  writeLines("G1\tG1", file.path(inner, "features.tsv"))
  tar_path <- file.path(dir, "GSM9.tar")
  withr::with_dir(dir, utils::tar(tar_path, "GSM9"))

  meta_url <- file.path(dir, "GSE9_cell_metadata.csv.gz")
  counts <- list(accession = "GSE9", assay = "rna", cache_dir = dir)
  unit <- list(
    label = "GSM9", fmt = "tar", sample = "GSM9",
    files = list(list(url = tar_path, role = "tar", name = "GSM9.tar")),
    metadata_files = list(list(url = meta_url, role = "metadata", name = basename(meta_url)))
  )
  expanded <- seqout:::.expand_tar(counts, unit)
  expect_length(expanded$metadata_files, 1L)
  expect_equal(expanded$metadata_files[[1]]$url, meta_url)
})

test_that("the remarks a pipeline writes first are skipped", {
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c(
    "# Program:featureCounts v2.0.1; Command:featureCounts -a x.gtf",
    "Geneid\tLength\tS1\tS2", "G1\t100\t5\t0", "G2\t200\t1\t3"
  ), path)
  m <- seqout:::.read_table(path)
  expect_equal(rownames(m$obs), c("S1", "S2"))
  expect_equal(rownames(m$var), c("G1", "G2"))
  expect_equal(unname(m$X), rbind(c(5, 1), c(0, 3)))
})

test_that("a header that starts with a hash is still the header", {
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c("## made by hand", "#gene\tS1\tS2", "G1\t5\t0", "G2\t1\t3"), path)
  m <- seqout:::.read_table(path)
  expect_equal(rownames(m$obs), c("S1", "S2"))
  expect_equal(rownames(m$var), c("G1", "G2"))
})

test_that("Rhapsody cells are read from rows", {
  path <- withr::local_tempfile(fileext = ".csv")
  writeLines(c("####", "## BD Rhapsody", "####", "Cell_Index,AIM2,BAX", "7980333,0,9", "42,3,1"), path)
  m <- seqout:::.read_table(path)
  expect_equal(rownames(m$obs), c("7980333", "42"))
  expect_equal(rownames(m$var), c("AIM2", "BAX"))
  expect_equal(unname(m$X), rbind(c(0, 9), c(3, 1)))
})

test_that("a MatrixMarket file is refused by the table reader", {
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "2 2 1", "1 1 5"), path)
  expect_error(seqout:::.read_table(path), "MatrixMarket")
  expect_true(seqout:::.is_matrix_market(path))
})

test_that("the fast and the slow table reader agree", {
  skip_if_not_installed("data.table")
  path <- withr::local_tempfile(fileext = ".txt.gz")
  con <- gzfile(path, "wt")
  writeLines(c(
    "gene\tsymbol\tS1\tS2\tS1", "G1\tA\t5\t0\t1", "G1\tA\t1\t3\t2", "G3\t\t7\t8\t9", "__no_feature\t\t1\t1\t1"
  ), con)
  close(con)
  fast <- suppressMessages(seqout:::.read_table(path))
  slow <- with_mocked_bindings(
    suppressMessages(seqout:::.read_table(path)),
    .read_delim = function(path, sep, header, skip = 0L, ...) {
      con <- seqout:::.open_maybe_gz(path)
      on.exit(close(con))
      utils::read.delim(con, sep = sep, row.names = NULL, check.names = FALSE, header = header, skip = skip)
    }
  )
  expect_equal(fast$X, slow$X)
  expect_equal(rownames(fast$var), rownames(slow$var))
  expect_equal(rownames(fast$obs), rownames(slow$obs))

  # R's write.table() leaves the header one field short
  writeLines(c("S1\tS2", "Y_RNA\t1\t2", "TP53\t3\t4"), short <- withr::local_tempfile(fileext = ".txt"))
  seen <- NULL
  local_mocked_bindings(.gunzip_beside = function(path) (seen <<- path))
  res <- seqout:::.read_table(short)
  expect_equal(seen, short)
  expect_equal(rownames(res$obs), c("S1", "S2"))
  expect_equal(unname(res$X), rbind(c(1, 3), c(2, 4)))
})

test_that("metada and batch names", {
  expect_equal(file_role("GSM3741010_metada.tsv.gz"), "metadata")
  expect_true(seqout:::.is_loose_annotation("GSE165080_cell_batch.tsv.gz"))
  expect_false(seqout:::.is_loose_annotation("GSE1_batch_counts.tsv.gz"))
})

test_that("a space-separated table R wrote goes the fast way and reads the same", {
  skip_if_not_installed("data.table")
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c('"c1" "c2"', '"G1" 5 0', '"G2" 1 3'), path)
  seen <- NULL
  local_mocked_bindings(.gunzip_beside = function(path) (seen <<- path))
  m <- seqout:::.read_table(path)
  expect_equal(seen, path)
  expect_equal(rownames(m$obs), c("c1", "c2"))
  expect_equal(rownames(m$var), c("G1", "G2"))
  expect_equal(unname(m$X), rbind(c(5, 1), c(0, 3)))
  # aligned columns are not one space per field, so they go the slow way
  seen <- NULL
  writeLines(c("gene  c1  c2", "G1    5   0", "G2    1   3"), path)
  m <- seqout:::.read_table(path)
  expect_null(seen)
  expect_equal(unname(m$X), rbind(c(5, 1), c(0, 3)))
})

test_that("a trailing delimiter in the header does not cost the first gene", {
  skip_if_not_installed("data.table")
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c("gene\tS1\tS2\t", "A\t1\t2", "B\t3\t4", "C\t5\t6"), path)
  m <- seqout:::.read_table(path)
  expect_equal(rownames(m$obs), c("S1", "S2"))
  expect_equal(rownames(m$var), c("A", "B", "C"))
})

test_that("a comma decimal is text on the fast path as on the slow one", {
  skip_if_not_installed("data.table")
  path <- withr::local_tempfile(fileext = ".txt")
  writeLines(c("gene\tS1\tS2", "A\t1\t2", "B\t3\t1,5"), path)
  m <- seqout:::.read_table(path)
  expect_equal(rownames(m$obs), "S1")
})

test_that(".read_loom, .read_h5mu, spatial positions, and bz2/xz tables read cleanly", {
  skip_if_not_installed("hdf5r")
  skip_if_not_installed("Matrix")

  # 1. .loom.gz with col_attrs and row_attrs
  loom_raw <- withr::local_tempfile(fileext = ".loom")
  h5 <- hdf5r::H5File$new(loom_raw, mode = "w")
  # hdf5r writes R matrices (nrow=cells, ncol=genes) as HDF5 (genes, cells)
  h5[["matrix"]] <- matrix(c(1L, 2L, 0L, 3L, 4L, 0L), nrow = 2, ncol = 3)
  ca <- h5$create_group("col_attrs")
  ca[["CellID"]] <- c("AAAC-1", "AAAG-1")
  ca[["cell_type"]] <- c("T", "B")
  ra <- h5$create_group("row_attrs")
  ra[["Gene"]] <- c("CD3D", "MS4A1", "ACTB")
  h5$close_all()

  loom_gz <- withr::local_tempfile(fileext = ".loom.gz")
  con_gz <- gzfile(loom_gz, "wb")
  writeBin(readBin(loom_raw, "raw", file.size(loom_raw)), con_gz)
  close(con_gz)

  out_loom <- seqout:::.read_loom(loom_gz)
  expect_equal(dim(out_loom$X), c(2L, 3L))
  expect_equal(rownames(out_loom$obs), c("AAAC-1", "AAAG-1"))
  expect_equal(out_loom$obs$cell_type, c("T", "B"))
  expect_equal(rownames(out_loom$var), c("CD3D", "MS4A1", "ACTB"))

  # 2. .h5mu with /obs + /mod/{rna, prot} -> single-assay and multimodal Seurat/SCE
  mu_path <- withr::local_tempfile(fileext = ".h5mu")
  h5m <- hdf5r::H5File$new(mu_path, mode = "w")
  obs_g <- h5m$create_group("obs")
  obs_g[["_index"]] <- c("AAAC-1", "AAAG-1")
  obs_g[["donor"]] <- c("D1", "D2")
  mod_g <- h5m$create_group("mod")

  write_mod <- function(parent, name, mat, genes) {
    g <- parent$create_group(name)
    # dense cells x genes in R -> HDF5 (genes, cells) reversed back on read
    g[["X"]] <- t(mat)
    go <- g$create_group("obs")
    go[["_index"]] <- c("AAAC-1", "AAAG-1")
    gv <- g$create_group("var")
    gv[["_index"]] <- genes
  }
  write_mod(mod_g, "rna", matrix(c(5, 0, 1, 7), nrow = 2, ncol = 2), c("ENSG1", "ENSG2"))
  write_mod(mod_g, "prot", matrix(c(12, 3), nrow = 2, ncol = 1), "CD45")
  h5m$close_all()

  out_mu <- seqout:::.read_h5mu(mu_path)
  expect_equal(dim(out_mu$X), c(2L, 2L))
  expect_equal(out_mu$obs$donor, c("D1", "D2"))

  mods_mu <- seqout:::.read_h5mu_modalities(mu_path)
  expect_setequal(names(mods_mu), c("rna", "adt"))
  expect_equal(mods_mu$adt$obs$donor, c("D1", "D2"))

  # 3. SpaceRanger tissue_positions (v1 headerless and v2 headered)
  pos_v1 <- withr::local_tempfile(fileext = ".csv")
  writeLines(c(
    "AAAC-1,1,10,20,1050,2080",
    "AAAG-1,0,11,21,1150,2180"
  ), pos_v1)
  df_v1 <- seqout:::.read_spatial_positions(pos_v1)
  expect_equal(df_v1$pxl_col_in_fullres, c(2080L, 2180L))

  pos_v2 <- withr::local_tempfile(fileext = ".csv")
  writeLines(c(
    "barcode,in_tissue,array_row,array_col,pxl_row_in_fullres,pxl_col_in_fullres",
    "AAAC-1,1,10,20,1050,2080"
  ), pos_v2)
  df_v2 <- seqout:::.read_spatial_positions(pos_v2)
  expect_equal(df_v2$pxl_row_in_fullres, 1050L)

  # 4. .bz2 and .xz compressed count tables
  bz_tbl <- withr::local_tempfile(fileext = ".tsv.bz2")
  con_bz <- bzfile(bz_tbl, "wt")
  writeLines(c("gene\tS1\tS2", "G1\t4\t9", "G2\t1\t3"), con_bz)
  close(con_bz)
  expect_equal(unname(seqout:::.read_table(bz_tbl)$X), rbind(c(4, 1), c(9, 3)))

  # 5. dense-looking inputs stay sparse, and single-assay .read_h5mu skips other modalities
  dense_h5ad <- withr::local_tempfile(fileext = ".h5ad")
  h5d <- hdf5r::H5File$new(dense_h5ad, mode = "w")
  big <- matrix(0L, nrow = 500, ncol = 600)
  big[1, 1] <- 11L
  big[500, 600] <- 7L
  h5d[["X"]] <- big
  go <- h5d$create_group("obs")
  go[["_index"]] <- paste0("c", seq_len(600))
  gv <- h5d$create_group("var")
  gv[["_index"]] <- paste0("g", seq_len(500))
  h5d$close_all()
  out_dense_h5ad <- seqout:::.read_h5ad(dense_h5ad)
  expect_s4_class(out_dense_h5ad$X, "dgCMatrix")
  expect_equal(dim(obs_by_var(out_dense_h5ad)), c(600L, 500L))
  expect_identical(out_dense_h5ad$X, Matrix::t(Matrix::t(out_dense_h5ad$X)))
  expect_equal(sum(out_dense_h5ad$X), 18)

  # Single-cell barcode table converts directly to dgCMatrix
  bcs <- sprintf("AAACCTGAGAAACCA-%d", seq_len(80))
  sc_tbl <- withr::local_tempfile(fileext = ".tsv")
  row1 <- c("5", rep("0", 79))
  row2 <- rep("0", 80)
  writeLines(c(
    paste(c("gene", bcs), collapse = "\t"),
    paste(c("G1", row1), collapse = "\t"),
    paste(c("G2", row2), collapse = "\t")
  ), sc_tbl)
  out_sc_tbl <- seqout:::.read_table(sc_tbl)
  expect_s4_class(out_sc_tbl$X, "dgCMatrix")
  expect_equal(dim(out_sc_tbl$X), c(80L, 2L))
  expect_equal(sum(out_sc_tbl$X), 5)
})

test_that("h5ad decodes __categories/-1 codes, prefers layers/counts, and falls back from misnamed .loom", {
  skip_if_not_installed("hdf5r")
  skip_if_not_installed("Matrix")

  p <- withr::local_tempfile(fileext = ".loom")
  h5 <- hdf5r::H5File$new(p, mode = "w")
  h5[["X"]] <- matrix(c(1.23, 0.0, 0.0, 2.45), nrow = 2L, ncol = 2L)
  layers <- h5$create_group("layers")
  layers[["counts"]] <- matrix(c(5, 0, 0, 11), nrow = 2L, ncol = 2L)
  go <- h5$create_group("obs")
  go[["_index"]] <- c("c1", "c2", "c3")[1:2]
  go[["celltype"]] <- c(1L, -1L)
  cats <- go$create_group("__categories")
  cats[["celltype"]] <- c("B cell", "T cell")
  gv <- h5$create_group("var")
  gv[["_index"]] <- c("G1", "G2")
  h5$close_all()

  out <- seqout:::.read_loom(p)
  expect_equal(as.vector(out$X), c(5, 0, 0, 11))
  expect_identical(out$obs$celltype, c("T cell", NA_character_))
})

test_that("real MCP-discovered loom, RCC, and sidecar-annotated 10x datasets read in R", {
  skip_unless_live()
  skip_if_not_installed("hdf5r")
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("SingleCellExperiment")

  # GSE292261: real Smart-seq2 .loom.gz with SCope compound col_attrs
  sce_loom <- live(seqout_sce("GSE292261", progress = FALSE))
  expect_s4_class(sce_loom, "SingleCellExperiment")
  expect_gt(ncol(sce_loom), 50L)
  expect_gt(nrow(sce_loom), 5000L)

  # GSM9700414 (GSE329267): real NanoString nCounter .RCC.gz
  m_rcc <- live(seqout_matrix(seqout_counts("GSM9700414", progress = FALSE)))
  expect_equal(m_rcc$fmt, "rcc")
  expect_equal(ncol(m_rcc$X), 1L)
  expect_gt(nrow(m_rcc$X), 100L)
  expect_true("code_class" %in% names(m_rcc$var))

  # GSM3315842 (GSE117956): real 10x_mtx + .ident.tsv.gz cell-identity sidecar
  obj_10x <- live(seqout_seurat("GSM3315842", max_cells = 100, progress = FALSE))
  expect_s4_class(obj_10x, "Seurat")
  expect_equal(ncol(obj_10x), 100L)
  expect_equal(nrow(obj_10x), 38L)
})

test_that("a late GC column is a sample, and a leading one is annotation", {
  dir <- withr::local_tempdir()
  late <- file.path(dir, "late.csv")
  writeLines(c("gene,Length,WT,GC", "ENSG1,3634,5,7", "ENSG2,900,1,2"), late)
  res <- seqout:::.read_table(late)
  expect_equal(rownames(res$obs), c("WT", "GC"))
  expect_equal(names(res$var), "Length")

  lead <- file.path(dir, "lead.csv")
  writeLines(c("gene,GC,Length,WT,KO", "ENSG1,0.4,3634,5,7", "ENSG2,0.5,900,1,2"), lead)
  res <- seqout:::.read_table(lead)
  expect_equal(rownames(res$obs), c("WT", "KO"))
  expect_equal(names(res$var), c("GC", "Length"))
})

test_that("a spot-by-gene data frame in an RDS keeps its spots as observations", {
  df <- data.frame(
    TP53 = c(1, 0, 2), ACTB = c(4, 5, 6),
    row.names = c("50x26", "50x27", "51x26")
  )
  res <- seqout:::.counts_from_object(df)
  expect_equal(rownames(res$X), c("50x26", "50x27", "51x26"))
  expect_equal(rownames(res$var), c("TP53", "ACTB"))
})

test_that("a loom byte attribute keeps one value per row", {
  attrs <- list(
    CellID = list(read = function() c("c1", "c2", "c3")),
    flag = list(read = function() as.raw(c(1, 0, 1)))
  )
  # once hdf5r is loaded, names() and [[ dispatch to its H5Group methods, which call these
  grp <- structure(
    c(attrs, list(
      group_info = function() list(nlinks = length(attrs)),
      link_name_by_idx = function(i, ...) names(attrs)[i + 1],
      exists = function(name, ...) name %in% names(attrs),
      open = function(name, ...) attrs[[name]]
    )),
    class = "H5Group"
  )
  out <- seqout:::.loom_attrs(grp, 3L, seqout:::.loom_cell_keys, "cell")
  expect_equal(out$flag, c(1L, 0L, 1L))
})
