test_that("seqout_seurat reads a seqout_matrix and carries obs into meta.data", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  obj <- seqout_seurat(mock_matrix(demo_X(), demo_obs()), project = "demo")

  expect_s4_class(obj, "Seurat")
  expect_equal(dim(obj), c(3, 2))
  expect_identical(unname(obj$group), c("a", "b"))
  expect_identical(obj@project.name, "demo")
})

test_that("a meta.data of the caller's own wins over obs", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  mine <- data.frame(mine = c("x", "y"), row.names = c("c1", "c2"))

  obj <- seqout_seurat(mock_matrix(demo_X(), demo_obs()), meta.data = mine)

  expect_identical(unname(obj$mine), c("x", "y"))
  expect_false("group" %in% names(obj[[]]))
})

test_that("an empty obs is not passed as meta.data", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  expect_s4_class(seqout_seurat(mock_matrix(demo_X())), "Seurat")
})

test_that("a series accession is read and bound before Seurat conversion", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  a <- mock_matrix(demo_X(), demo_obs())
  a$sample <- "GSM1"
  b <- mock_matrix(demo_X(), data.frame(kind = c("x", "y"), row.names = c("c1", "c2")))
  b$sample <- "GSM2"

  testthat::local_mocked_bindings(
    seqout_counts = function(accession, ...) mock_counts(accession),
    .select_units = function(counts, sample = NULL, ...) list(list(label = "GSM1"), list(label = "GSM2")),
    .read_selected = function(counts, units, ...) list(GSM1 = a, GSM2 = b)
  )

  obj <- seqout_seurat("GSE297547", sample = c("GSM1", "GSM2"), max_cells = 1)

  expect_s4_class(obj, "Seurat")
  expect_equal(ncol(obj), 2)
  expect_identical(sort(unique(obj$sample)), c("GSM1", "GSM2"))
})

test_that("anything that is neither a matrix nor one accession is rejected", {
  skip_if_not_installed("SeuratObject")

  expect_error(seqout_seurat(tibble::tibble(unit = "a")), "seqout_matrix")
  expect_error(seqout_seurat(c("GSM1", "GSM2")), "seqout_matrix")
  expect_error(seqout_seurat(NA_character_), "seqout_matrix")
})

test_that("a GSM with no readable matrix says so, and one with several says to pick", {
  skip_if_not_installed("SeuratObject")
  units <- tibble::tibble(unit = c("u1", "u2"), preferred = c(TRUE, TRUE))

  testthat::local_mocked_bindings(seqout_counts = function(...) units[0, ])
  expect_error(seqout_seurat("GSM1"), "no supplementary file")

  testthat::local_mocked_bindings(seqout_counts = function(...) units)
  expect_error(seqout_seurat("GSM1"), "ships 2 matrices")
})

test_that("seqout_seurat attaches fragments to Misc when fragments = TRUE", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  a <- mock_matrix(demo_X(), demo_obs())
  a$sample <- "GSM1"
  frag_tbl <- tibble::tibble(
    sample = "GSM1", file = "GSM1_atac_fragments.tsv.gz",
    url = "ftp://h/GSM1_atac_fragments.tsv.gz", indexed = TRUE,
    path = "/tmp/GSM1_atac_fragments.tsv.gz"
  )

  testthat::local_mocked_bindings(
    seqout_counts = function(accession, ...) mock_counts(accession),
    .select_units = function(counts, sample = NULL, ...) list(list(label = "GSM1")),
    .read_selected = function(counts, units, ...) list(GSM1 = a),
    .find_fragments = function(counts, sample = NULL, fallback_series = FALSE) frag_tbl,
    .download_fragments_tibble = function(counts, out) frag_tbl
  )

  obj <- seqout_seurat("GSE156478", sample = "GSM1", fragments = TRUE, progress = FALSE)
  expect_equal(SeuratObject::Misc(obj, slot = "fragments"), frag_tbl)
})

test_that("seqout_seurat creates a Spatial assay and FOV when spatial coordinates exist", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  sp_obs <- data.frame(
    in_tissue = c(1L, 1L),
    array_row = c(10L, 11L),
    array_col = c(20L, 21L),
    pxl_row_in_fullres = c(100, 150),
    pxl_col_in_fullres = c(200, 250),
    row.names = c("c1", "c2")
  )
  m <- mock_matrix(demo_X(), sp_obs)
  obj <- seqout_seurat(m)

  expect_identical(SeuratObject::DefaultAssay(obj), "Spatial")
  expect_identical(SeuratObject::Assays(obj), "Spatial")
  expect_true(length(SeuratObject::Images(obj)) >= 1L)
  coords <- SeuratObject::GetTissueCoordinates(obj)
  expect_equal(nrow(coords), 2L)
})

test_that("spatial asset helpers filter NONE URLs and skip hires PNG when lowres exists", {
  names <- c(
    "GSM1_tissue_positions_list.csv.gz",
    "GSM1_scalefactors_json.json.gz",
    "GSM1_tissue_lowres_image.png.gz",
    "GSM1_tissue_hires_image.png.gz"
  )
  files <- lapply(names, function(n) list(sample = "GSM1", name = n, url = paste0("https://h/", n)))
  picked <- vapply(.spatial_for(list(sample = "GSM1"), files), function(f) f$url, "")
  expect_false(any(grepl("hires", picked)))
  expect_true(any(grepl("lowres", picked)))
  expect_equal(
    .urls_in_records(list("NONE", "", "https://h/a.mtx.gz")),
    "https://h/a.mtx.gz"
  )
})

test_that("seqout_seurat deduplicates feature names that collide after Seurat's '_' -> '-' rewrite", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  X <- Matrix::Matrix(c(1, 2, 3, 4),
    nrow = 2, ncol = 2, sparse = TRUE,
    dimnames = list(c("HLA_A", "HLA-A"), c("c1", "c2"))
  )
  obj <- seqout_seurat(mock_matrix(X, demo_obs()))
  expect_equal(nrow(obj), 2L)
})

test_that("seqout_seurat uses var$symbol by default and keeps Ensembl IDs with gene_names = FALSE", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  ids <- c("ENSG00000141510", "ENSG00000012048", "ENSG00000243485")
  X <- Matrix::Matrix(seq_len(6),
    nrow = 3, ncol = 2, sparse = TRUE,
    dimnames = list(ids, c("c1", "c2"))
  )
  var <- data.frame(
    gene_id = ids,
    symbol = c("TP53", "TP53", ""),
    row.names = ids,
    stringsAsFactors = FALSE
  )
  m <- mock_matrix(X, demo_obs(), var)

  obj_default <- seqout_seurat(m)
  expect_identical(rownames(obj_default), c("TP53", "TP53.1", "ENSG00000243485"))

  obj_ids <- seqout_seurat(m, gene_names = FALSE)
  expect_identical(rownames(obj_ids), ids)
})

test_that(".name_by_gene keeps Ensembl IDs gracefully when no symbol column and genevintage fails or is absent", {
  skip_if_not_installed("Matrix")

  ids <- c("ENSG00000141510", "ENSG00000012048")
  X <- Matrix::Matrix(seq_len(4),
    nrow = 2, ncol = 2, sparse = TRUE,
    dimnames = list(ids, c("c1", "c2"))
  )
  m <- mock_matrix(X, demo_obs(), data.frame(row.names = ids))

  testthat::local_mocked_bindings(
    seqout_gene_names = function(...) stop("offline")
  )
  out <- .name_by_gene(m, quiet = TRUE)
  expect_identical(rownames(out$X), ids)
})

test_that("Seqout2Seurat builds a ready-to-plot Visium Seurat object on real GSM8881930", {
  skip_on_cran()
  skip_if_offline()
  skip_if_not_installed("Seurat")
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  cache <- tempfile("visium_")
  on.exit(unlink(cache, recursive = TRUE), add = TRUE)
  counts <- SeqoutListCounts("GSM8881930", cache_dir = cache, progress = FALSE)
  sp <- Seqout2Seurat(counts, progress = FALSE)

  expect_s4_class(sp, "Seurat")
  expect_identical(SeuratObject::DefaultAssay(sp), "Spatial")
  expect_identical(SeuratObject::Images(sp), "GSM8881930")
  expect_equal(ncol(sp), 601L)
  expect_equal(nrow(SeuratObject::GetTissueCoordinates(sp)), 601L)
  expect_false(any(grepl("hires", list.files(cache))))
  p <- Seurat::SpatialFeaturePlot(sp, features = "nCount_Spatial")
  expect_s3_class(p, "gg")
})

test_that("seqout_seurat indexes the fragments it downloads", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  a <- mock_matrix(demo_X(), demo_obs())
  a$sample <- "GSM1"
  frag_tbl <- tibble::tibble(
    sample = "GSM1", file = "GSM1_fragments.tsv.gz", url = "ftp://h/GSM1_fragments.tsv.gz",
    indexed = FALSE, path = "/cache/GSM1_fragments.tsv.gz"
  )
  indexed <- frag_tbl
  indexed$indexed <- TRUE
  indexed$path <- "/cache/GSM1_fragments.tsv.sorted.gz"

  testthat::local_mocked_bindings(
    seqout_counts = function(accession, ...) mock_counts(accession),
    .select_units = function(counts, sample = NULL, ...) list(list(label = "GSM1")),
    .read_selected = function(counts, units, ...) list(GSM1 = a),
    .find_fragments = function(counts, sample = NULL, fallback_series = FALSE) frag_tbl,
    .download_fragments_tibble = function(counts, out) frag_tbl,
    .index_fragments_tibble = function(out) indexed
  )

  obj <- seqout_seurat("GSE156478", sample = "GSM1", fragments = TRUE, progress = FALSE)
  expect_equal(SeuratObject::Misc(obj, slot = "fragments"), indexed)
  lazy <- seqout_seurat("GSE156478", sample = "GSM1", fragments = FALSE, progress = FALSE)
  expect_equal(SeuratObject::Misc(lazy, slot = "fragments"), frag_tbl)
})
