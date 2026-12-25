skip_if_no <- function(pkg) skip_if_not_installed(pkg)

mk_bc_r <- function(i, prefix = "") {
  alph <- c("A", "C", "G", "T")
  bits <- vapply(0:15, function(k) alph[bitwAnd(bitwShiftR(i, 2L * k), 3L) + 1L], character(1))
  paste0(prefix, paste0(bits, collapse = ""), "-1")
}

make_sparse_mat <- function(genes, cells, val = 10L) {
  m <- Matrix::Matrix(0, nrow = length(genes), ncol = length(cells), sparse = TRUE)
  if (length(genes) > 0L && length(cells) > 0L) {
    idx <- seq_len(length(cells))
    ridx <- ((idx - 1L) %% length(genes)) + 1L
    m[cbind(ridx, idx)] <- val
  }
  rownames(m) <- genes
  colnames(m) <- cells
  methods::as(methods::as(m, "generalMatrix"), "CsparseMatrix")
}

make_seqout_matrix <- function(X, obs = NULL, var = NULL, accession = "GSM1",
                               sidecar_joins = list(), gene_name_failed = FALSE) {
  if (is.null(obs)) {
    obs <- data.frame(row.names = colnames(X))
  } else {
    rownames(obs) <- colnames(X)
  }
  if (is.null(var)) {
    var <- data.frame(row.names = rownames(X))
  } else {
    rownames(var) <- rownames(X)
  }
  structure(
    list(
      X = X,
      obs = obs,
      var = var,
      kind = "single_cell",
      format = "10x_mtx",
      accession = accession,
      source = paste0(accession, "_matrix.mtx.gz"),
      evidence = "synthetic",
      metadata_fields = character(0),
      sidecar_joins = sidecar_joins,
      gene_name_failed = gene_name_failed
    ),
    class = "seqout_matrix"
  )
}

build_local_counts <- function(accession, files_df, cache_dir, samples_df = NULL) {
  cache <- new.env(parent = emptyenv())
  assign("files", files_df, envir = cache)
  if (!is.null(samples_df)) {
    assign("samples", samples_df, envir = cache)
  } else {
    assign("samples", tibble::tibble(), envir = cache)
  }
  structure(
    list(
      accession = accession,
      assay = "rna",
      cache_dir = cache_dir,
      sample_metadata = !is.null(samples_df),
      progress = FALSE,
      feature_type = "Gene Expression",
      cache = cache
    ),
    class = "seqout_counts"
  )
}

write_gz_text <- function(path, lines) {
  con <- gzfile(path, "wb")
  on.exit(close(con))
  writeBin(charToRaw(paste0(paste(lines, collapse = "\n"), "\n")), con)
  path
}

write_local_triplet <- function(dir, stem, genes, cells, val = 10L, gz = TRUE) {
  m <- make_sparse_mat(genes, cells, val = val)
  mtx <- file.path(dir, paste0(stem, "_matrix.mtx"))
  Matrix::writeMM(m, mtx)
  bc <- file.path(dir, paste0(stem, "_barcodes.tsv"))
  writeLines(cells, bc)
  ft <- file.path(dir, paste0(stem, "_features.tsv"))
  writeLines(paste(genes, genes, "Gene Expression", sep = "\t"), ft)
  if (!gz) {
    return(c(mtx, bc, ft))
  }
  out <- character(3)
  for (i in seq_along(c(mtx, bc, ft))) {
    src <- c(mtx, bc, ft)[i]
    dst <- paste0(src, ".gz")
    raw_bytes <- readBin(src, "raw", n = file.info(src)$size)
    con <- gzfile(dst, "wb")
    writeBin(raw_bytes, con)
    close(con)
    unlink(src)
    out[i] <- dst
  }
  out
}

# Multi-unit .tar.gz archives + study-level sample sidecars

test_that("multi-unit .tar.gz lists, filters before loading, and combines all members", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  stage <- file.path(dir, "stage")
  dir.create(stage)
  cache_dir <- file.path(dir, "cache")
  dir.create(cache_dir)

  genes <- c("TP53", "ACTB", "GAPDH", "CD3D", "MS4A1")
  # GSE234933 layout
  samples_info <- list(
    HN1 = list(cells = vapply(1:6, mk_bc_r, character(1)), hpv = "Negative", site = "Oral cavity"),
    HN2 = list(cells = vapply(101:106, mk_bc_r, character(1)), hpv = "Positive", site = "Oropharynx"),
    HN7 = list(cells = vapply(201:206, mk_bc_r, character(1)), hpv = "Negative", site = "Oral cavity")
  )
  rds_names <- character(0)
  for (nm in names(samples_info)) {
    fn <- paste0(nm, "_gex_raw_counts.rds")
    saveRDS(make_sparse_mat(genes, samples_info[[nm]]$cells, val = 1500L), file.path(stage, fn))
    rds_names <- c(rds_names, fn)
  }
  tar_path <- file.path(dir, "GSE234933_MGH_HNSCC_gex_raw_counts.tar.gz")
  withr::with_dir(stage, utils::tar(tar_path, files = rds_names, compression = "gzip"))

  sample_ann <- write_gz_text(
    file.path(dir, "GSE234933_MGH_HNSCC_sample_annotation.txt.gz"),
    c(
      "Sample\tSex\tAge\tHPV-Status\tOriginal anatomic site",
      "HN1\tMale\t61\tNegative\tOral cavity",
      "HN2\tFemale\t54\tPositive\tOropharynx",
      "HN7\tMale\t68\tNegative\tOral cavity"
    )
  )

  # GEO spells the subject "patient HN1"
  geo_samples <- tibble::tibble(
    sample = c("GSM7480742", "GSM7480743", "GSM7480748"),
    title = c("HN1 tumor", "HN2 tumor", "HN7 tumor"),
    subject = c("patient HN1", "patient HN2", "patient HN7"),
    tissue = c("oral cavity", "oropharynx", "oral cavity")
  )

  files_df <- tibble::tibble(
    url = c(tar_path, sample_ann),
    name = basename(c(tar_path, sample_ann)),
    role = file_role(basename(c(tar_path, sample_ann))),
    sample = NA_character_,
    platform = NA_character_,
    member = NA_character_,
    size = file.info(c(tar_path, sample_ann))$size
  )
  u <- build_local_counts("GSE234933", files_df, cache_dir, samples_df = geo_samples)

  expanded <- SeqoutUnits(u, expand_tar = TRUE)
  expect_equal(nrow(expanded), 3L)
  expect_setequal(expanded$sample, c("HN1", "HN2", "HN7"))
  expect_true("HPV-Status" %in% names(expanded))
  expect_true("Original anatomic site" %in% names(expanded))
  expect_equal(
    expanded$`HPV-Status`[match(c("HN1", "HN2", "HN7"), expanded$sample)],
    c("Negative", "Positive", "Negative")
  )
  extract_dir <- paste0(tar_path, ".extracted")
  expect_true(file.exists(file.path(extract_dir, ".tar_members.txt")))
  # listing extracts no payload
  expect_false(any(file.exists(file.path(extract_dir, rds_names))))

  sub_mats <- matrices(
    u,
    sample = function(df) df[["HPV-Status"]] == "Negative" & df[["Original anatomic site"]] == "Oral cavity"
  )
  expect_length(sub_mats, 2L)
  expect_setequal(vapply(sub_mats, function(m) m$member_id, character(1)), c("HN1", "HN7"))
  # HN2 was not selected
  expect_false(file.exists(file.path(extract_dir, "HN2_gex_raw_counts.rds")))
  expect_true(file.exists(file.path(extract_dir, "HN1_gex_raw_counts.rds")))
  expect_true(file.exists(file.path(extract_dir, "HN7_gex_raw_counts.rds")))
  expect_true(all(sub_mats[[1]]$obs[["HPV-Status"]] == "Negative"))
  expect_true(all(sub_mats[[1]]$obs[["Original anatomic site"]] == "Oral cavity"))

  by_vec <- matrices(u, sample = c("HN1", "HN7"))
  expect_length(by_vec, 2L)
  by_df <- matrices(u, sample = expanded[expanded$`HPV-Status` == "Negative", , drop = FALSE])
  expect_length(by_df, 2L)

  expect_error(seqout_matrix(u), "3 units|sample")

  first_m <- seqout_matrix(u, sample = "first")
  expect_equal(ncol(first_m$X), 6L)

  all_mats <- matrices(u)
  expect_length(all_mats, 3L)
  expect_equal(sum(vapply(all_mats, function(m) ncol(m$X), integer(1))), 18L)

  raw_tar_unit <- seqout:::.counts_units(u)[[1]]
  compat_one <- seqout:::.expand_tar(u, raw_tar_unit)
  expect_equal(compat_one$fmt, "rds")
})

# Unfiltered droplet matrix + multi-sample sidecar + annotated_only

test_that("unfiltered droplet matrices join unit-scoped cell sidecar, attach sample sidecar, and support annotated_only", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  stage <- file.path(dir, "stage")
  dir.create(stage)
  cache_dir <- file.path(dir, "cache")
  dir.create(cache_dir)

  genes <- c("TP53", "ACTB", "GAPDH", "CD3D")
  # 4 real cells (UMI 2000), 146 empty droplets (UMI 2)
  bc_hn1 <- vapply(1:150, mk_bc_r, character(1))
  bc_hn7 <- vapply(501:650, mk_bc_r, character(1))

  mk_unfiltered <- function(bcs) {
    m <- make_sparse_mat(genes, bcs, val = 2L)
    m[, 1:4] <- make_sparse_mat(genes, bcs[1:4], val = 2000L)
    m
  }
  saveRDS(mk_unfiltered(bc_hn1), file.path(stage, "HN1_gex_raw_counts.rds"))
  saveRDS(mk_unfiltered(bc_hn7), file.path(stage, "HN7_gex_raw_counts.rds"))
  tar_path <- file.path(dir, "GSE234933_gex_raw_counts.tar.gz")
  withr::with_dir(
    stage,
    utils::tar(tar_path, files = c("HN1_gex_raw_counts.rds", "HN7_gex_raw_counts.rds"), compression = "gzip")
  )

  # 108 rows: unscoped, 5% needs 6 matches and HN1 has 4
  cell_lines <- c("sample_barcode\tsample\tmajor_state\tminor_state")
  for (i in 1:4) {
    cell_lines <- c(cell_lines, sprintf("HN1_%s\tHN1\tT_cell\tCD8_%d", bc_hn1[i], i))
    cell_lines <- c(cell_lines, sprintf("HN7_%s\tHN7\tMyeloid\tMacro_%d", bc_hn7[i], i))
  }
  for (s in 2:6) {
    for (j in 1:20) {
      cell_lines <- c(cell_lines, sprintf("HN%d_%s\tHN%d\tOther\tSub", s, mk_bc_r(1000L + s * 100L + j), s))
    }
  }
  cell_ann <- write_gz_text(file.path(dir, "GSE234933_MGH_HNSCC_cell_annotation.txt.gz"), cell_lines)
  sample_ann <- write_gz_text(
    file.path(dir, "GSE234933_MGH_HNSCC_sample_annotation.txt.gz"),
    c(
      "Sample\tHPV-Status\tOriginal anatomic site",
      "HN1\tNegative\tOral cavity",
      "HN7\tNegative\tOral cavity"
    )
  )

  files_df <- tibble::tibble(
    url = c(tar_path, cell_ann, sample_ann),
    name = basename(c(tar_path, cell_ann, sample_ann)),
    role = file_role(basename(c(tar_path, cell_ann, sample_ann))),
    sample = NA_character_,
    platform = NA_character_,
    member = NA_character_,
    size = file.info(c(tar_path, cell_ann, sample_ann))$size
  )
  u <- build_local_counts("GSE234933", files_df, cache_dir)

  msgs <- testthat::capture_messages(
    m_all <- seqout_matrix(u, sample = "HN1", annotated_only = FALSE)
  )
  expect_equal(ncol(m_all$X), 150L)
  expect_equal(sum(!is.na(m_all$obs$major_state)), 4L)
  expect_equal(sum(is.na(m_all$obs$major_state)), 146L)
  expect_true(all(m_all$obs[["HPV-Status"]] == "Negative"))
  expect_true(all(m_all$obs[["Original anatomic site"]] == "Oral cavity"))
  expect_true(any(grepl("unfiltered.*annotated_only = TRUE", msgs, ignore.case = TRUE)))
  expect_true(length(m_all$sidecar_joins) >= 2L)

  m_filt <- seqout_matrix(u, sample = "HN1", annotated_only = TRUE)
  expect_equal(ncol(m_filt$X), 4L)
  expect_false(anyNA(m_filt$obs$major_state))
  expect_equal(m_filt$obs$major_state, rep("T_cell", 4L))
  expect_true(all(m_filt$obs[["HPV-Status"]] == "Negative"))

  both <- matrices(u, annotated_only = TRUE)
  expect_length(both, 2L)
  rep <- seqout_combine_audit(both, quiet = TRUE)
  expect_true(nrow(rep$units$sidecar_joins) >= 4L)
})

# Archive integrity checks & refuse silent partial assembly

test_that("file integrity catches truncated gzip, tar.gz, and HTML error pages", {
  dir <- withr::local_tempdir()

  good_gz <- write_gz_text(file.path(dir, "good.mtx.gz"), c("%%MatrixMarket", "1 1 1"))
  expect_true(is.na(seqout:::.check_file_integrity(good_gz)))

  raw_gz <- readBin(good_gz, "raw", n = file.info(good_gz)$size)
  bad_gz <- file.path(dir, "bad.mtx.gz")
  writeBin(raw_gz[seq_len(max(4L, length(raw_gz) - 8L))], bad_gz)
  err <- seqout:::.check_file_integrity(bad_gz)
  expect_true(is.character(err) && grepl("gzip|truncated|corrupt", err, ignore.case = TRUE))

  html_gz <- file.path(dir, "err.tsv.gz")
  writeLines("<html><body>503 Service Unavailable</body></html>", html_gz)
  err_html <- seqout:::.check_file_integrity(html_gz)
  expect_true(is.character(err_html) && grepl("HTML", err_html, ignore.case = TRUE))

  empty_gz <- file.path(dir, "empty.mtx.gz")
  file.create(empty_gz)
  err_empty <- seqout:::.check_file_integrity(empty_gz)
  expect_true(is.character(err_empty) && grepl("empty", err_empty, ignore.case = TRUE))
})

test_that("multi-unit read refuses silent partial assembly by default and supports skip_failed = TRUE", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  cache_dir <- file.path(dir, "cache")
  dir.create(cache_dir)

  genes <- c("TP53", "ACTB", "GAPDH")
  p1 <- write_local_triplet(dir, "GSM1", genes, c("AAACCTGAGTATTGGA-1", "AAACCTGAGTCACGCC-1"), val = 1500L)
  p2 <- write_local_triplet(dir, "GSM2", genes, c("AAAGCAAGTCCGAATT-1", "AAAGCAAGTCCGTTGG-1"), val = 1500L)

  # truncate GSM2
  raw_m2 <- readBin(p2[1], "raw", n = file.info(p2[1])$size)
  writeBin(raw_m2[seq_len(max(6L, length(raw_m2) - 10L))], p2[1])

  all_paths <- c(p1, p2)
  files_df <- tibble::tibble(
    url = all_paths,
    name = basename(all_paths),
    role = file_role(basename(all_paths)),
    sample = c(rep("GSM1", 3L), rep("GSM2", 3L)),
    platform = NA_character_,
    member = NA_character_,
    size = file.info(all_paths)$size
  )
  u <- build_local_counts("GSE215403", files_df, cache_dir)

  # the error names the unit and its cache path
  expect_error(
    matrices(u),
    regexp = "Refusing partial cohort assembly.*GSM2.*GSM2_matrix\\.mtx\\.gz"
  )

  expect_warning(
    mats_ok <- matrices(u, skip_failed = TRUE),
    regexp = "Skipping 1 of 2 unreadable unit"
  )
  expect_length(mats_ok, 1L)
  expect_equal(names(mats_ok), "GSM1")
  failed_attr <- attr(mats_ok, "failed_units")
  expect_length(failed_attr, 1L)
  expect_equal(failed_attr[[1]]$unit, "GSM2")
  expect_true(any(grepl("GSM2_matrix\\.mtx\\.gz", failed_attr[[1]]$paths)))

  rep <- seqout_combine_audit(mats_ok, failed_units = failed_attr, quiet = TRUE)
  expect_equal(rep$n_units_requested, 2L)
  expect_equal(rep$n_units_combined, 1L)
  expect_equal(rep$n_units_failed, 1L)
  expect_equal(nrow(rep$units$failed), 1L)
  expect_equal(rep$units$failed$unit, "GSM2")
  expect_true(any(grepl("Partial cohort: combined 1/2", rep$warnings)))
})

# Pre-combine cohort compatibility & provenance audit

test_that("audit (a): feature namespace classification & Ensembl vs HGNC mismatch warning", {
  skip_if_no("Matrix")

  # GRCh38-like: 75% HGNC, 25% ENSG fallback
  grch38_like <- c(
    paste0("GENE", seq_len(75)),
    sprintf("ENSG%011d", seq_len(25))
  )
  expect_equal(seqout:::.classify_feature_namespace(grch38_like), "HGNC symbol")
  mgi_like <- c("Actb", "Gapdh", "B2m", "C1qa", "H2-Ab1", "Gm42418", "0610005C13Rik", "mt-Nd1")
  expect_equal(seqout:::.classify_feature_namespace(mgi_like), "MGI symbol")
  expect_equal(
    seqout:::.classify_feature_namespace(sprintf("ENSG%011d", 1:10)),
    "Ensembl ENSG"
  )
  expect_equal(
    seqout:::.classify_feature_namespace(sprintf("ENSG%011d.1", 1:10)),
    "Ensembl ENSG (versioned)"
  )

  m_ens <- make_seqout_matrix(
    make_sparse_mat(sprintf("ENSG%011d", 1:20), paste0("C", 1:5), val = 1500L),
    accession = "StudyA"
  )
  m_sym <- make_seqout_matrix(
    make_sparse_mat(c("TP53", "ACTB", "GAPDH", "CD3D", "MS4A1", "EGFR", "KRAS", "MYC", "PTPRC", "NKG7"),
      paste0("D", 1:5),
      val = 1500L
    ),
    accession = "StudyB"
  )
  rep <- SeqoutCombineAudit(list(StudyA = m_ens, StudyB = m_sym), quiet = TRUE)
  expect_true(rep$features$namespace_mismatch)
  expect_equal(unname(rep$features$namespaces["StudyA"]), "Ensembl ENSG")
  expect_equal(unname(rep$features$namespaces["StudyB"]), "HGNC symbol")
  expect_true(any(grepl("Feature namespace mismatch", rep$warnings)))

  m_fail <- make_seqout_matrix(
    make_sparse_mat(sprintf("ENSG%011d", 1:10), paste0("E", 1:5), val = 1500L),
    accession = "StudyFail",
    gene_name_failed = TRUE
  )
  rep_fail <- seqout_combine_audit(list(StudyFail = m_fail, StudyB = m_sym), quiet = TRUE)
  expect_equal(rep_fail$features$gene_name_resolution_failed, "StudyFail")
  expect_true(any(grepl("Gene-name resolution incomplete or failed", rep_fail$warnings)))
})

test_that("audit (b): >10% feature drop warning and duplicate-symbol collision count", {
  skip_if_no("Matrix")
  g1 <- c(paste0("GENE", 1:20), "TP53", "TP53.1", "AC004556.1", "AC004556.2")
  g2 <- c(paste0("GENE", 1:15), "TP53", "AC004556.1", "AC004556.2")
  m1 <- make_seqout_matrix(make_sparse_mat(g1, paste0("C", 1:4), val = 1500L), accession = "U1")
  m2 <- make_seqout_matrix(make_sparse_mat(g2, paste0("D", 1:4), val = 1500L), accession = "U2")

  rep <- seqout_combine_audit(list(U1 = m1, U2 = m2), join = "inner", quiet = TRUE)
  expect_equal(rep$features$n_intersection, 18L)
  expect_equal(rep$features$n_union, 24L)
  expect_true(any(grepl("drops >10% of features", rep$warnings)))
  u1_row <- rep$features$per_unit[rep$features$per_unit$unit == "U1", ]
  expect_equal(u1_row$n_dropped, 6L)
  # TP53.1 is a collision; clones AC004556.1/.2 are not
  expect_equal(u1_row$n_duplicate_symbols, 1L)
})

test_that("audit (c) & (d): metadata synonym drift and unavailable axes", {
  skip_if_no("Matrix")
  genes <- c("TP53", "ACTB", "GAPDH", "CD3D")
  m1 <- make_seqout_matrix(
    make_sparse_mat(genes, paste0("C", 1:4), val = 1500L),
    obs = data.frame(
      Sex = rep("Male", 4),
      donor = rep("P1", 4),
      library_id = rep("L1", 4),
      tissue = rep("Lung", 4),
      cell_type = rep("T", 4),
      stringsAsFactors = FALSE
    ),
    accession = "U1"
  )
  m2 <- make_seqout_matrix(
    make_sparse_mat(genes, paste0("D", 1:4), val = 1500L),
    obs = data.frame(
      gender = rep("Female", 4),
      patient = rep("P2", 4),
      batch = rep("B2", 4),
      tissue = rep("Lung", 4),
      CellType = rep("B", 4),
      stringsAsFactors = FALSE
    ),
    accession = "U2"
  )
  rep <- seqout_combine_audit(list(U1 = m1, U2 = m2), quiet = TRUE)
  expect_true("tissue" %in% rep$metadata$matched$column)
  expect_setequal(rep$metadata$naming_drift$axis, c("donor", "batch", "sex", "celltype"))
  expect_true(any(grepl("Metadata naming drift for sex", rep$warnings)))
  expect_true(any(grepl("Metadata naming drift for donor", rep$warnings)))
  expect_true(any(grepl("Metadata naming drift for batch", rep$warnings)))
  expect_true(all(c("disease", "age", "platform") %in% rep$metadata$unavailable))

  # no batch or donor at all
  m3 <- make_seqout_matrix(
    make_sparse_mat(genes, paste0("E", 1:4), val = 1500L),
    obs = data.frame(tissue = rep("Liver", 4), stringsAsFactors = FALSE),
    accession = "U3"
  )
  m4 <- make_seqout_matrix(
    make_sparse_mat(genes, paste0("F", 1:4), val = 1500L),
    obs = data.frame(tissue = rep("Liver", 4), stringsAsFactors = FALSE),
    accession = "U4"
  )
  rep_missing <- seqout_combine_audit(list(U3 = m3, U4 = m4), quiet = TRUE)
  expect_true(all(c("donor", "batch") %in% rep_missing$metadata$unavailable))
  expect_equal(nrow(rep_missing$metadata$naming_drift), 0L)
})

test_that("audit (e): raw-droplet vs filtered-count and integer vs normalized scale warnings", {
  skip_if_no("Matrix")
  genes <- c("TP53", "ACTB", "GAPDH", "CD3D")
  # median UMI 4 vs 2000
  m_raw <- make_seqout_matrix(make_sparse_mat(genes, paste0("C", 1:10), val = 4L), accession = "RawDrop")
  m_filt <- make_seqout_matrix(make_sparse_mat(genes, paste0("D", 1:10), val = 2000L), accession = "FiltCell")
  rep_umi <- seqout_combine_audit(list(RawDrop = m_raw, FiltCell = m_filt), quiet = TRUE)
  expect_true(any(grepl("Mixed unfiltered droplets.*filtered count matrices", rep_umi$warnings)))

  # integer counts vs log-normalized
  m_norm_mat <- make_sparse_mat(genes, paste0("E", 1:10), val = 1L)
  m_norm_mat@x <- log1p(m_norm_mat@x * 2.75)
  m_norm <- make_seqout_matrix(m_norm_mat, accession = "NormMat")
  rep_norm <- seqout_combine_audit(list(FiltCell = m_filt, NormMat = m_norm), quiet = TRUE)
  expect_true(any(grepl("Mixed raw integer counts.*non-integer/normalized", rep_norm$warnings)))
})

test_that("audit (f): seqout_combine_report is stored in Seurat Misc, SCE metadata, and prints cleanly", {
  skip_if_no("Matrix")
  genes <- c("TP53", "ACTB", "GAPDH", "CD3D")
  dir <- withr::local_tempdir()
  cache_dir <- file.path(dir, "cache")
  dir.create(cache_dir)

  p1 <- write_local_triplet(dir, "GSM1", genes, c("AAACCTGAGTATTGGA-1", "AAACCTGAGTCACGCC-1"), val = 1500L)
  p2 <- write_local_triplet(dir, "GSM2", genes, c("AAAGCAAGTCCGAATT-1", "AAAGCAAGTCCGTTGG-1"), val = 1500L)
  all_paths <- c(p1, p2)
  files_df <- tibble::tibble(
    url = all_paths,
    name = basename(all_paths),
    role = file_role(basename(all_paths)),
    sample = c(rep("GSM1", 3L), rep("GSM2", 3L)),
    platform = NA_character_,
    member = NA_character_,
    size = file.info(all_paths)$size
  )
  u <- build_local_counts("GSE999999", files_df, cache_dir)

  m_list <- matrices(u)
  rep <- seqout_combine_audit(m_list, quiet = TRUE)
  expect_s3_class(rep, "seqout_combine_report")
  expect_no_warning(capture.output(print(rep)))

  if (requireNamespace("SeuratObject", quietly = TRUE)) {
    obj <- suppressMessages(seqout_seurat(u))
    s_rep <- SeuratObject::Misc(obj, "seqout_combine_report")
    expect_s3_class(s_rep, "seqout_combine_report")
    expect_equal(s_rep$n_units_combined, 2L)
    expect_equal(s_rep$features$n_intersection, 4L)
  }

  if (requireNamespace("SingleCellExperiment", quietly = TRUE)) {
    sce <- suppressMessages(seqout_sce(u))
    sce_rep <- sce@metadata$seqout_combine_report
    expect_s3_class(sce_rep, "seqout_combine_report")
    expect_equal(sce_rep$n_units_combined, 2L)
    expect_equal(sce_rep$features$n_intersection, 4L)
  }
})

# Per-sample gene-name provenance & cross-sample symbol conflicts

write_ensembl_triplet <- function(dir, stem, ens_ids, symbols, cells, val = 100L) {
  m <- make_sparse_mat(ens_ids, cells, val = val)
  mtx <- file.path(dir, paste0(stem, "_matrix.mtx"))
  Matrix::writeMM(m, mtx)
  bc <- file.path(dir, paste0(stem, "_barcodes.tsv"))
  writeLines(cells, bc)
  ft <- file.path(dir, paste0(stem, "_features.tsv"))
  writeLines(paste(ens_ids, symbols, "Gene Expression", sep = "\t"), ft)
  out <- character(3)
  for (i in seq_along(c(mtx, bc, ft))) {
    src <- c(mtx, bc, ft)[i]
    dst <- paste0(src, ".gz")
    raw_bytes <- readBin(src, "raw", n = file.info(src)$size)
    con <- gzfile(dst, "wb")
    writeBin(raw_bytes, con)
    close(con)
    unlink(src)
    out[i] <- dst
  }
  out
}

test_that("per-sample gene-name provenance tracks file columns, collisions, conflicts, and gene_names = FALSE", {
  skip_if_no("Matrix")
  skip_if_no("SingleCellExperiment")
  dir <- withr::local_tempdir()
  cache_dir <- file.path(dir, "cache")
  dir.create(cache_dir)

  ens_ids <- c(
    "ENSG00000141510", "ENSG00000141511", "ENSG00000012048",
    "ENSG00000184640", "ENSG00000999999"
  )
  # SEPT9 vs SEPTIN9 conflict; TP53 collides; the last id is unmapped
  sym1 <- c("TP53", "TP53", "BRCA1", "SEPT9", "")
  sym2 <- c("TP53", "TP53", "BRCA1", "SEPTIN9", "")

  p1 <- write_ensembl_triplet(dir, "GSM1", ens_ids, sym1, c("AAACCTGAGTATTGGA-1", "AAACCTGAGTCACGCC-1"), val = 1500L)
  p2 <- write_ensembl_triplet(dir, "GSM2", ens_ids, sym2, c("AAAGCAAGTCCGAATT-1", "AAAGCAAGTCCGTTGG-1"), val = 1500L)
  all_paths <- c(p1, p2)
  files_df <- tibble::tibble(
    url = all_paths,
    name = basename(all_paths),
    role = file_role(basename(all_paths)),
    sample = c(rep("GSM1", 3L), rep("GSM2", 3L)),
    platform = NA_character_,
    member = NA_character_,
    size = file.info(all_paths)$size
  )
  u <- build_local_counts("GSE888888", files_df, cache_dir)

  expect_warning(
    sce <- suppressMessages(seqout_sce(u, gene_names = TRUE)),
    regexp = "Cross-sample gene-symbol disagreement.*ENSG00000184640"
  )
  expect_true("TP53" %in% rownames(sce))
  expect_true("TP53.1" %in% rownames(sce))
  expect_true("ENSG00000999999" %in% rownames(sce))

  ps <- SeqoutGeneReport(sce, per_sample = TRUE)
  expect_equal(nrow(ps), 2L)
  expect_setequal(ps$sample, c("GSM1", "GSM2"))
  expect_true(all(ps$original_namespace == "Ensembl ENSG"))
  expect_true(all(ps$final_namespace == "HGNC symbol"))
  expect_true(all(startsWith(ps$source, "file_column:")))
  expect_true(all(ps$n_features == 5L))
  expect_true(all(ps$n_mapped == 4L))
  expect_true(all(ps$n_unmapped == 1L))
  expect_true(all(ps$n_collisions == 1L))

  conflicts <- attr(ps, "symbol_conflicts")
  expect_equal(nrow(conflicts), 1L)
  expect_equal(conflicts$gene_id, "ENSG00000184640")
  expect_true(grepl("SEPT9", conflicts$symbols) && grepl("SEPTIN9", conflicts$symbols))

  feat_rep <- SeqoutGeneReport(sce)
  expect_equal(nrow(feat_rep), 5L)
  expect_equal(feat_rep$original, ens_ids)
  expect_equal(feat_rep$status, c("mapped", "mapped", "mapped", "mapped", "unmapped"))
  expect_equal(nrow(attr(feat_rep, "per_sample")), 2L)

  expect_no_warning(capture.output(print(sce@metadata$seqout_gene_provenance)))

  sce_ids <- suppressWarnings(suppressMessages(seqout_sce(u, gene_names = FALSE)))
  ps_ids <- SeqoutGeneReport(sce_ids, per_sample = TRUE)
  expect_true(all(ps_ids$source == "kept_ids"))
  expect_true(all(ps_ids$final_namespace == "Ensembl ENSG"))

  if (requireNamespace("SeuratObject", quietly = TRUE)) {
    obj <- suppressWarnings(suppressMessages(seqout_seurat(u, gene_names = TRUE)))
    ps_s <- SeqoutGeneReport(obj, per_sample = TRUE)
    expect_equal(nrow(ps_s), 2L)
    expect_s3_class(SeuratObject::Misc(obj, "seqout_gene_provenance"), "seqout_gene_provenance")
  }

  if (requireNamespace("genevintage", quietly = TRUE)) {
    ens_only <- c("ENSG00000141510", "ENSG00000012048", "ENSG00000139618")
    m_ens1 <- make_seqout_matrix(make_sparse_mat(ens_only, c("C1", "C2"), val = 100L), accession = "GSM10")
    m_ens2 <- make_seqout_matrix(make_sparse_mat(ens_only, c("D1", "D2"), val = 100L), accession = "GSM11")
    bound_ens <- seqout:::.bind_units(list(GSM10 = m_ens1, GSM11 = m_ens2), audit = FALSE)
    testthat::local_mocked_bindings(
      geneid2name = function(ids, species, release, assembly, source, quiet) {
        out <- c("TP53", "BRCA1", "BRCA2")
        attr(out, "mapped") <- c(TRUE, TRUE, TRUE)
        attr(out, "species") <- "human"
        attr(out, "release") <- "112"
        attr(out, "assembly") <- "GRCh38"
        attr(out, "source") <- "ensembl"
        out
      },
      .package = "genevintage"
    )
    sce_gv <- suppressMessages(seqout_sce(bound_ens, gene_names = TRUE))
    ps_gv <- SeqoutGeneReport(sce_gv, per_sample = TRUE)
    expect_equal(nrow(ps_gv), 2L)
    expect_setequal(ps_gv$sample, c("GSM10", "GSM11"))
    expect_true(all(ps_gv$source == "genevintage"))
    expect_true(all(ps_gv$species == "human"))
    expect_true(all(ps_gv$release == "112"))
    expect_true(all(ps_gv$assembly == "GRCh38"))
    expect_true(all(ps_gv$annotation_source == "ensembl"))
    expect_true(all(ps_gv$n_mapped == 3L))
  }
})

# Generic counts + metadata helper (SeqoutCountData / seqout_count_data)

test_that("SeqoutCountData returns aligned counts, metadata, features, and provenance ready for DESeq2/edgeR", {
  ens_ids <- c("ENSG00000141510", "ENSG00000012048", "ENSG00000139618", "ENSG00000146648")
  symbols <- c("TP53", "BRCA1", "BRCA2", "EGFR")
  # gene 4 totals 4, below min_counts
  mat <- matrix(
    c(
      50, 60, 120, 140,
      80, 90, 200, 220,
      30, 40, 15, 25,
      1, 1, 1, 1
    ),
    nrow = 4L, ncol = 4L, byrow = TRUE,
    dimnames = list(ens_ids, c("GSM1", "GSM2", "GSM3", "GSM4"))
  )
  obs <- data.frame(
    condition = factor(c("ctrl", "ctrl", "treated", "treated")),
    donor = c("D1", "D2", "D3", "D4"),
    row.names = colnames(mat),
    stringsAsFactors = FALSE
  )
  var <- data.frame(gene_name = symbols, row.names = ens_ids, stringsAsFactors = FALSE)
  m <- make_seqout_matrix(mat, obs = obs, var = var, accession = "GSE135251")
  m$kind <- "bulk"

  dat <- suppressMessages(SeqoutCountData(m, min_counts = 10, integer = TRUE))
  expect_s3_class(dat, "seqout_count_data")
  expect_equal(dim(dat$counts), c(3L, 4L))
  expect_equal(rownames(dat$counts), c("TP53", "BRCA1", "BRCA2"))
  expect_identical(colnames(dat$counts), rownames(dat$metadata))
  expect_identical(rownames(dat$counts), rownames(dat$features))
  expect_equal(storage.mode(dat$counts), "integer")
  expect_equal(as.character(dat$metadata$condition), c("ctrl", "ctrl", "treated", "treated"))
  expect_equal(dat$features$gene_id, ens_ids[1:3])
  expect_no_warning(capture.output(print(dat)))

  ps <- SeqoutGeneReport(dat, per_sample = TRUE)
  expect_equal(ps$original_namespace, "Ensembl ENSG")
  expect_equal(ps$final_namespace, "HGNC symbol")
  expect_equal(ps$source, "file_column:gene_name")

  if (requireNamespace("DESeq2", quietly = TRUE)) {
    dds <- suppressMessages(DESeq2::DESeqDataSetFromMatrix(
      countData = dat$counts,
      colData = dat$metadata,
      design = ~condition
    ))
    expect_s4_class(dds, "DESeqDataSet")
    dds_sf <- DESeq2::estimateSizeFactors(dds)
    expect_true(all(is.finite(DESeq2::sizeFactors(dds_sf))))
  }

  m_frac <- make_seqout_matrix(mat + 0.4, obs = obs, var = var, accession = "GSE135251")
  expect_error(SeqoutCountData(m_frac, integer = TRUE), "fractional values")
  dat_round <- suppressMessages(SeqoutCountData(m_frac, round_counts = TRUE))
  expect_equal(storage.mode(dat_round$counts), "integer")

  mat_neg <- mat
  mat_neg[1, 1] <- -5
  m_neg <- make_seqout_matrix(mat_neg, obs = obs, var = var, accession = "GSE135251")
  expect_error(SeqoutCountData(m_neg, round_counts = TRUE), "negative values")
})

test_that("Seqout2DESeq2 and Seqout2EdgeR wrap SeqoutCountData cleanly with gene provenance", {
  ens_ids <- c("ENSG00000141510", "ENSG00000012048", "ENSG00000139618", "ENSG00000146648")
  symbols <- c("TP53", "BRCA1", "BRCA2", "EGFR")
  mat <- matrix(
    c(
      50, 60, 120, 140,
      80, 90, 200, 220,
      30, 40, 15, 25,
      1, 1, 1, 1
    ),
    nrow = 4L, ncol = 4L, byrow = TRUE,
    dimnames = list(ens_ids, c("GSM1", "GSM2", "GSM3", "GSM4"))
  )
  obs <- data.frame(
    condition = factor(c("ctrl", "ctrl", "treated", "treated")),
    donor = c("D1", "D2", "D3", "D4"),
    row.names = colnames(mat),
    stringsAsFactors = FALSE
  )
  var <- data.frame(gene_name = symbols, row.names = ens_ids, stringsAsFactors = FALSE)
  m <- make_seqout_matrix(mat, obs = obs, var = var, accession = "GSE135251")
  m$kind <- "bulk"

  if (requireNamespace("DESeq2", quietly = TRUE) &&
    requireNamespace("SummarizedExperiment", quietly = TRUE)) {
    dds <- suppressMessages(Seqout2DESeq2(m, design = ~condition, min_counts = 10))
    expect_s4_class(dds, "DESeqDataSet")
    expect_equal(dim(dds), c(3L, 4L))
    expect_equal(rownames(dds), c("TP53", "BRCA1", "BRCA2"))
    expect_equal(as.character(SummarizedExperiment::rowData(dds)$gene_id), ens_ids[1:3])
    ps_d <- SeqoutGeneReport(dds, per_sample = TRUE)
    expect_equal(ps_d$source, "file_column:gene_name")
    dds_sf <- DESeq2::estimateSizeFactors(dds)
    expect_true(all(is.finite(DESeq2::sizeFactors(dds_sf))))
  }

  if (requireNamespace("edgeR", quietly = TRUE)) {
    y0 <- suppressMessages(Seqout2EdgeR(m, min_counts = 10))
    expect_s4_class(y0, "DGEList")
    expect_equal(dim(y0), c(3L, 4L))
    expect_equal(rownames(y0), c("TP53", "BRCA1", "BRCA2"))
    expect_equal(y0$genes$gene_id, ens_ids[1:3])
    ps_e <- SeqoutGeneReport(y0, per_sample = TRUE)
    expect_equal(ps_e$source, "file_column:gene_name")

    y1 <- suppressMessages(Seqout2EdgeR(m, group = "condition", min_counts = 10))
    expect_equal(as.character(y1$samples$group), c("ctrl", "ctrl", "treated", "treated"))
    y1 <- edgeR::normLibSizes(y1)
    expect_true(all(is.finite(y1$samples$norm.factors)))

    # edgeR takes fractional counts
    m_frac <- make_seqout_matrix(mat + 0.4, obs = obs, var = var, accession = "GSE135251")
    y_frac <- suppressMessages(Seqout2EdgeR(m_frac))
    expect_s4_class(y_frac, "DGEList")

    mat_neg <- mat
    mat_neg[1, 1] <- -2
    m_neg <- make_seqout_matrix(mat_neg, obs = obs, var = var, accession = "GSE135251")
    expect_error(Seqout2EdgeR(m_neg), "negative values")
  }
})


# Partial cohorts and failed reads are reported at every level

truncate_file <- function(path) {
  raw <- readBin(path, "raw", n = file.info(path)$size)
  writeBin(raw[seq_len(max(6L, length(raw) - 10L))], path)
}

supp_rows <- function(paths, sample) {
  tibble::tibble(
    url = paths, name = basename(paths), role = file_role(basename(paths)),
    sample = sample, platform = NA_character_, member = NA_character_,
    size = file.info(paths)$size
  )
}

tar_gz_of <- function(path, files) {
  withr::with_dir(dirname(files[1]), utils::tar(path, basename(files), compression = "gzip", tar = "internal"))
  path
}

test_that("skip_failed records a corrupt tar as a failed unit", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  genes <- c("TP53", "ACTB")
  good <- write_local_triplet(dir, "GSM1", genes, c(mk_bc_r(1), mk_bc_r(2)))
  inner <- file.path(dir, "in")
  dir.create(inner)
  tar <- tar_gz_of(file.path(dir, "GSM2_matrices.tar.gz"), write_local_triplet(inner, "S2", genes, mk_bc_r(3)))
  truncate_file(tar)
  tar2 <- tar_gz_of(file.path(dir, "GSE1_more.tar.gz"), write_local_triplet(inner, "GSM3", genes, mk_bc_r(4)))
  files <- rbind(supp_rows(good, "GSM1"), supp_rows(tar, "GSM2"))
  cache <- file.path(dir, "cache")
  dir.create(cache)
  u <- build_local_counts("GSE1", files, cache)

  expect_error(matrices(u))
  for (sample in list(NULL, c("GSM1", "GSM2"))) {
    expect_warning(mats <- matrices(u, sample = sample, skip_failed = TRUE), "Skipping 1 of 2")
    expect_named(mats, "GSM1")
    expect_equal(attr(mats, "failed_units")[[1]]$sample, "GSM2")
  }

  # an unreadable archive does not hide a sample that another one holds
  u2 <- build_local_counts("GSE1", rbind(files, supp_rows(tar2, NA_character_)), cache)
  suppressWarnings({
    expect_length(matrices(u2, sample = "GSM3", skip_failed = TRUE), 1L)
    expect_error(matrices(u2, sample = "GSM9", skip_failed = TRUE), "GSM9")
  })
})

test_that("pool_counts reports the units skipped inside a study", {
  skip_if_no("Matrix")
  dir <- withr::local_tempdir()
  made <- lapply(c(GSE1 = 0L, GSE2 = 1L), function(k) {
    files <- lapply(1:3, function(i) {
      gsm <- paste0("GSM", k, i)
      supp_rows(write_local_triplet(dir, gsm, c("TP53", "ACTB"), mk_bc_r(10L * k + i)), gsm)
    })
    cache <- file.path(dir, paste0("cache", k))
    dir.create(cache)
    build_local_counts(paste0("GSE", k + 1L), do.call(rbind, files), cache)
  })
  truncate_file(file.path(dir, "GSM02_matrix.mtx.gz"))
  local_mocked_bindings(seqout_counts = function(accession, ...) made[[accession]])
  for (studies in list("GSE1", c("GSE1", "GSE2"))) {
    out <- suppressWarnings(suppressMessages(
      pool_counts(studies, skip_failed = TRUE, sample_metadata = FALSE)
    ))
    rep <- out$combine_report
    n <- 3L * length(studies)
    expect_equal(rep$n_units_requested, n)
    expect_equal(rep$n_units_combined, n - 1L)
    expect_equal(rep$n_units_failed, 1L)
    expect_equal(rep$units$failed$sample, "GSM02")
    expect_true(any(grepl(sprintf("Partial cohort: combined %d/%d", n - 1L, n), rep$warnings)))
  }
})

test_that("a gene-name failure after the bind reaches the combine report", {
  skip_if_no("Matrix")
  ids <- sprintf("ENSG%011d", 1:4)
  mk <- function(acc, var = NULL) {
    make_seqout_matrix(make_sparse_mat(ids, c(mk_bc_r(1), mk_bc_r(2))), var = var, accession = acc)
  }
  check <- function(m) {
    rep <- suppressWarnings(suppressMessages(seqout:::.name_by_gene(m)))$combine_report
    expect_equal(rep$features$gene_name_resolution_failed, c("GSM1", "GSM2"))
    expect_equal(sum(grepl("Gene-name resolution", rep$warnings)), 1L)
  }
  bind <- function(...) suppressMessages(seqout:::.bind_units(list(...), audit = TRUE))
  # the file's own name column is blank
  blank <- data.frame(gene_name = rep("", 4L))
  check(bind(mk("GSM1", blank), mk("GSM2", blank)))
  # the lookup fails
  skip_if_no("genevintage")
  local_mocked_bindings(seqout_gene_names = function(...) stop("offline"))
  check(bind(mk("GSM1"), mk("GSM2")))
})

test_that("min_counts and round_counts apply to a prebuilt seqout_count_data", {
  mat <- matrix(c(50.4, 60, 1, 1), 2L, 2L, byrow = TRUE, dimnames = list(c("TP53", "EGFR"), c("GSM1", "GSM2")))
  dat <- suppressMessages(SeqoutCountData(make_seqout_matrix(mat)))
  skip_if_no("edgeR")
  y <- suppressMessages(Seqout2EdgeR(dat, min_counts = 10, round_counts = TRUE))
  expect_equal(rownames(y), "TP53")
  expect_equal(unname(y$counts[1, ]), c(50, 60))
  expect_error(Seqout2EdgeR(dat, min_counts = -1), "non-negative")
  skip_if_no("DESeq2")
  dds <- suppressMessages(Seqout2DESeq2(dat, min_counts = 10, round_counts = TRUE))
  expect_equal(rownames(dds), "TP53")
})

test_that("a body that fails its check leaves no partial file", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "x.mtx.gz")
  local_mocked_bindings(
    .accelerate = function(urls, ...) rep(FALSE, length(urls)),
    .retry_pause = function(...) NULL,
    .fetch_batched = function(urls, parts, ...) {
      for (p in parts) writeLines("x", p)
      rep(NA_character_, length(urls))
    },
    .check_file_integrity = function(...) "unreadable file"
  )
  expect_error(seqout:::.curl_download("https://example.org/x.mtx.gz", path, quiet = TRUE), "unreadable file")
  expect_length(list.files(dir), 0L)
})
