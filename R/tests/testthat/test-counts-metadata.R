# fixtures/file-roles.tsv and sidecar-cases.json also drive python/tests/test_counts_meta.py

FTP <- "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1/suppl"

meta_file <- function(name, sample = NA_character_) {
  tibble::tibble(
    url = paste0(FTP, "/", name), role = file_role(name),
    sample = sample, platform = NA_character_, member = NA_character_, name = name
  )
}

meta_units <- function(names, sample = NA_character_) {
  files <- do.call(rbind, Map(meta_file, names, sample))
  seqout:::.group_units(files, "GSE1")
}

unit_metadata <- function(u) vapply(u$metadata_files, function(f) f$name, character(1))

write_text <- function(path, text, gz = FALSE) {
  con <- if (gz) gzfile(path, "wb") else file(path, "wb")
  on.exit(close(con))
  writeBin(charToRaw(text), con)
  path
}

local_file <- function(path) list(url = path, role = file_role(path), name = basename(path))

# one spelling for a value in either client: 13.0 and 13 are both "13"
as_text <- function(x) {
  if (is.numeric(x)) {
    out <- format(x, trim = TRUE, digits = 15, drop0trailing = TRUE)
    out[is.na(x)] <- NA
    return(out)
  }
  as.character(x)
}

join_sidecar <- function(obs, df, sample = NULL) {
  hit <- seqout:::.locate_cells(rownames(obs), df, sample)
  if (is.null(hit)) obs else seqout:::.merge_obs_metadata(obs, df, hit$key, hit$rows)
}

write_triplet <- function(dir, barcodes, stem = "GSM1") {
  n <- length(barcodes)
  paths <- file.path(dir, paste0(stem, c("_matrix.mtx", "_barcodes.tsv", "_features.tsv")))
  writeLines(c(
    "%%MatrixMarket matrix coordinate integer general", sprintf("2 %d %d", n, n),
    sprintf("%d %d %d", 1L + (seq_len(n) - 1L) %% 2L, seq_len(n), seq_len(n))
  ), paths[1])
  writeLines(barcodes, paths[2])
  writeLines(c("G1\tG1", "G2\tG2"), paths[3])
  Map(
    function(p, role) list(url = p, role = role, name = basename(p)),
    paths, c("mtx", "barcodes", "features")
  ) |> unname()
}

fake_counts <- function(dir, samples = NULL) {
  cache <- new.env(parent = emptyenv())
  if (!is.null(samples)) assign("samples", samples, envir = cache)
  list(accession = "GSE1", assay = "rna", cache_dir = dir, cache = cache)
}

mtx_unit <- function(files, sample = "GSM1", metadata = list(), label = sample) {
  list(
    label = label, fmt = "10x_mtx", sample = sample, platform = NA_character_,
    files = files, metadata_files = metadata
  )
}

test_that("file roles agree with the Python client on every fixture name", {
  rows <- utils::read.delim(test_path("fixtures", "file-roles.tsv"), stringsAsFactors = FALSE)
  expect_gt(nrow(rows), 100)
  expect_equal(file_role(rows$name), rows$role)
  expect_equal(seqout:::.is_loose_annotation(rows$name), rows$loose == 1L)
  for (gse in c(
    "GSE164378", "GSE158055", "GSE149614", "GSE131907", "GSE156625",
    "GSE178341", "GSE125449", "GSE151530", "GSE176078"
  )) {
    expect_true(any(startsWith(rows$name, gse)), info = gse)
  }
})

test_that("generic annotation words stay tables by name alone", {
  # a bulk study ships "all_samples.txt" as its counts. The name cannot tell
  names <- c(
    "GSE178341_crc10x_full_c295v4_submit_cluster.csv.gz", "GSE125449_Set1_samples.txt.gz",
    "GSE151530_Info.txt.gz", "GSE1_cell_info.tsv", "GSE1_clusters.csv",
    "GSE1.cells.txt.gz", "GSE1-coldata.csv"
  )
  expect_equal(file_role(names), rep("table", length(names)))
  expect_true(all(seqout:::.is_loose_annotation(names)))
})

test_that("a loose annotation name needs the word last and no counts word", {
  names <- c(
    "GSE1_sample_counts.txt", "GSE1_cluster_expression.csv", "GSE1_cells_umi.tsv.gz",
    "GSE1_cluster_markers.csv", "GSE1_information_sheet.txt", "GSE1_samples.xlsx",
    "GSE1_resample.txt", "GSE1_cluster.h5"
  )
  expect_false(any(seqout:::.is_loose_annotation(names)))
})

test_that("metatables is annotation by name", {
  expect_equal(file_role("GSE178341_crc10x_full_c295v4_submit_metatables.csv.gz"), "metadata")
})

test_that("loose annotation attaches beside a 10x h5 (GSE178341)", {
  units <- meta_units(c(
    "GSE178341_crc10x_full_c295v4_submit.h5",
    "GSE178341_crc10x_full_c295v4_submit_cluster.csv.gz",
    "GSE178341_crc10x_full_c295v4_submit_metatables.csv.gz"
  ))
  preferred <- Filter(function(u) isTRUE(u$preferred), units)
  expect_equal(vapply(preferred, function(u) u$fmt, ""), "10x_h5")
  expect_true(seqout:::.unit_has_metadata(preferred[[1]]))
  expect_length(preferred[[1]]$metadata_files, 2)
  # the name alone cannot rule out counts, so the table stays selectable
  others <- Filter(function(u) !isTRUE(u$preferred), units)
  expect_equal(vapply(others, function(u) u$fmt, ""), "table")
})

test_that("loose annotation attaches to each series-level triplet (GSE125449)", {
  names <- as.vector(outer(
    c("matrix.mtx.gz", "barcodes.tsv.gz", "genes.tsv.gz", "samples.txt.gz"), 1:2,
    function(part, i) sprintf("GSE125449_Set%d_%s", i, part)
  ))
  units <- Filter(function(u) u$fmt == "10x_mtx", meta_units(names))
  expect_equal(vapply(units, function(u) u$label, ""), c("gse125449_set1", "gse125449_set2"))
  for (u in units) {
    expect_equal(
      unit_metadata(u), c("GSE125449_Set1_samples.txt.gz", "GSE125449_Set2_samples.txt.gz")
    )
  }
})

test_that("a lone series-level triplet keeps the accession as its label", {
  units <- meta_units(c(
    "GSE151530_matrix.mtx.gz", "GSE151530_barcodes.tsv.gz",
    "GSE151530_genes.tsv.gz", "GSE151530_Info.txt.gz"
  ))
  preferred <- Filter(function(u) isTRUE(u$preferred), units)
  expect_length(preferred, 1)
  expect_equal(preferred[[1]]$fmt, "10x_mtx")
  expect_equal(preferred[[1]]$label, "GSE1")
  expect_equal(unit_metadata(preferred[[1]]), "GSE151530_Info.txt.gz")
})

test_that("without a single-cell matrix a loose name stays a readable table", {
  for (names in list(
    "GSE1_all_samples.txt.gz",
    c("GSE1_all_samples.txt.gz", "GSE1_raw_counts.txt.gz"),
    c("GSE1_samples.txt", "GSE1_seurat.rds"),
    c("GSE1_info.csv", "GSE1_RAW.tar")
  )) {
    units <- meta_units(names)
    unit_files <- unlist(lapply(units, function(u) vapply(u$files, function(f) f$name, "")))
    expect_true(names[1] %in% unit_files, info = names[1])
    expect_false(any(vapply(units, function(u) names[1] %in% unit_metadata(u), NA)))
  }
})

test_that("a loose table never costs a series a unit", {
  # a single-cell sample, a sample that is a dense table, and a bulk table
  units <- meta_units(
    c(
      "GSM1_matrix.mtx.gz", "GSM1_barcodes.tsv.gz", "GSM1_features.tsv.gz",
      "GSM2_T_cells.txt.gz", "GSE1_bulk_samples.txt.gz"
    ),
    sample = c("GSM1", "GSM1", "GSM1", "GSM2", NA)
  )
  tables <- Filter(function(u) u$fmt == "table", units)
  expect_setequal(
    vapply(tables, function(u) u$files[[1]]$name, ""),
    c("GSE1_bulk_samples.txt.gz", "GSM2_T_cells.txt.gz")
  )
  gsm2 <- Filter(function(u) identical(u$sample, "GSM2"), units)[[1]]
  expect_true(gsm2$preferred)
  expect_false("GSM2_T_cells.txt.gz" %in% unit_metadata(gsm2))
})

test_that("a counts word keeps a table a unit beside a matrix", {
  units <- meta_units(c(
    "GSM1_matrix.mtx.gz", "GSM1_barcodes.tsv.gz", "GSM1_features.tsv.gz",
    "GSE176078_Wu_etal_2021_bulkRNAseq_raw_counts.txt.gz"
  ), sample = c("GSM1", "GSM1", "GSM1", NA))
  expect_setequal(vapply(units, function(u) u$fmt, ""), c("10x_mtx", "table"))
  expect_false(any(vapply(units, seqout:::.unit_has_metadata, NA)))
})

test_that("layouts without annotation report none", {
  layouts <- list(
    c("GSM6932346_Can_matrix.mtx.gz", "GSM6932346_Can_barcodes.tsv.gz", "GSM6932346_Can_features.tsv.gz"),
    c("GSM5076749_HCC1.matrix.mtx.gz", "GSM5076749_HCC1.barcodes.tsv.gz", "GSM5076749_HCC1.features.tsv.gz"),
    c("GSM7996327_sc24-matrix.mtx.gz", "GSM7996327_sc24-barcodes.tsv.gz", "GSM7996327_sc24-features.tsv.gz"),
    "GSM6340558_YX296_processed_data.tar.gz"
  )
  for (names in layouts) {
    units <- meta_units(names, sample = sub("_.*", "", names[1]))
    expect_length(units, 1)
    expect_false(seqout:::.unit_has_metadata(units[[1]]), info = names[1])
    expect_length(units[[1]]$metadata_files, 0)
  }
})

test_that("per-sample annotation reaches only its own sample (GSE164378)", {
  parts <- c("matrix.mtx.gz", "barcodes.tsv.gz", "features.tsv.gz")
  names <- c(
    paste0("GSM1_RNA-", parts), paste0("GSM2_RNA-", parts),
    "GSE1_sc.meta.data_3P.csv.gz", "GSM2_TCRab_annotations.csv.gz"
  )
  units <- meta_units(names, sample = c(rep("GSM1", 3), rep("GSM2", 3), NA, "GSM2"))
  by_sample <- stats::setNames(lapply(units, unit_metadata), vapply(units, function(u) u$sample, ""))
  expect_equal(by_sample$GSM1, "GSE1_sc.meta.data_3P.csv.gz")
  expect_equal(by_sample$GSM2, c("GSM2_TCRab_annotations.csv.gz", "GSE1_sc.meta.data_3P.csv.gz"))
})

test_that("raw counts are preferred over a normalised copy", {
  for (names in list(
    c("GSE131907_Lung_Cancer_normalized_log2TPM_matrix.rds.gz", "GSE131907_Lung_Cancer_raw_UMI_matrix.rds.gz"),
    c("GSE149614_HCC.scRNAseq.S71915.normalized.txt.gz", "GSE149614_HCC.scRNAseq.S71915.count.txt.gz")
  )) {
    preferred <- Filter(function(u) isTRUE(u$preferred), meta_units(names))
    expect_equal(vapply(preferred, function(u) u$files[[1]]$name, ""), names[2])
  }
})

test_that("a raw triplet stays preferred over an annotated h5ad (GSE156625)", {
  # the h5ad carries obs, but its X is whatever the authors left there
  units <- meta_units(c(
    "GSE156625_HCCmatrix.mtx.gz", "GSE156625_HCCbarcodes.tsv.gz", "GSE156625_HCCgenes.tsv.gz",
    "GSE156625_HCCscanpyobj.h5ad.gz", "GSE156625_HCCF_integrated.RData.gz"
  ))
  by_fmt <- stats::setNames(units, vapply(units, function(u) u$fmt, ""))
  expect_true(by_fmt[["10x_mtx"]]$preferred)
  expect_false(seqout:::.unit_has_metadata(by_fmt[["10x_mtx"]]))
  expect_false(by_fmt$h5ad$preferred)
  expect_true(seqout:::.unit_has_metadata(by_fmt$h5ad))
  expect_true(seqout:::.unit_has_metadata(by_fmt$rds))
})

test_that("the sidecar join agrees with the Python client on every fixture case", {
  skip_if_not_installed("jsonlite")
  cases <- jsonlite::fromJSON(test_path("fixtures", "sidecar-cases.json"), simplifyVector = FALSE)
  expect_gte(length(cases), 30)
  dir <- withr::local_tempdir()
  for (case in cases) {
    cells <- unlist(case$cells)
    obs <- data.frame(row.names = make.unique(cells))
    for (nm in names(case$obs)) obs[[nm]] <- unlist(case$obs[[nm]])
    path <- write_text(file.path(dir, case$file), case$text, gz = isTRUE(case$gz))
    df <- seqout:::.read_metadata_file(path)
    out <- if (is.null(df)) obs else join_sidecar(obs, df, case$sample)

    expect_equal(nrow(out), length(cells), info = case$name)
    expect_equal(setdiff(names(out), names(case$obs)), names(case$expect), info = case$name)
    for (col in names(case$expect)) {
      want <- vapply(case$expect[[col]], function(v) if (is.null(v)) NA_character_ else v, "")
      expect_equal(as_text(out[[col]]), want, info = paste(case$name, col, sep = ": "))
    }
    for (nm in names(case$obs)) {
      expect_equal(out[[nm]], unlist(case$obs[[nm]]), info = case$name)
    }
    unlink(path)
  }
})

test_that("chance collisions with a sibling library do not join", {
  obs <- data.frame(row.names = sprintf("BC%04d-1", 0:999))
  # 1000 rows for another library. 10 barcodes coincide, as about 1% do in 10x
  df <- data.frame(
    barcode = c(sprintf("BC%04d-1", 0:9), sprintf("XX%04d-1", 0:989)), celltype = "wrong"
  )
  expect_null(seqout:::.locate_cells(rownames(obs), df))
  expect_equal(ncol(join_sidecar(obs, df)), 0)
})

test_that("a series table still joins a small unit", {
  cells <- sprintf("S1_BC%05d", 0:49)
  df <- data.frame(cell = c(cells, sprintf("S2_BC%05d", 0:99949)), celltype = "T")
  out <- join_sidecar(data.frame(row.names = cells), df)
  expect_false(anyNA(out$celltype))
})

test_that("a raw matrix keeps the annotation of its called cells", {
  cells <- sprintf("BC%05d-1", 0:4999)
  out <- join_sidecar(data.frame(row.names = cells), data.frame(barcode = cells[1:60], celltype = "T"))
  expect_equal(sum(!is.na(out$celltype)), 60)
})

test_that("a subsampled unit keeps its annotation", {
  keys <- sprintf("BC%05d-1", 0:19999)
  df <- data.frame(barcode = keys, celltype = paste0("t", (0:19999) %% 7))
  i <- seq(1, 20000, by = 100)
  out <- join_sidecar(data.frame(row.names = keys[i]), df)
  expect_equal(out$celltype, df$celltype[i])
})

test_that("a stricter spelling wins unless a looser one doubles it", {
  cells <- sprintf("B%03d-1", 0:99)
  # the sample's own prefixed rows, and another sample's rows for the rest
  keys <- c(sprintf("GSM1_B%03d-1", 0:59), sprintf("GSM2_B%03d-1", 60:99))
  expect_equal(sum(!is.na(seqout:::.match_cell_ids(cells, keys, "GSM1"))), 60)

  # 5 chance twins under the exact spelling, the real rows under -N stripped
  keys <- c(sprintf("B%03d-1", 0:4), sprintf("B%03d-2", 5:99))
  expect_equal(sum(!is.na(seqout:::.match_cell_ids(cells, keys))), 100)
})

test_that("exact matches win over looser spellings", {
  df <- data.frame(barcode = c("AAAC-1", "AAAG"), celltype = c("T", "B"))
  out <- join_sidecar(data.frame(row.names = c("AAAC-1", "AAAG-1")), df)
  expect_equal(out$celltype, c("T", NA))
})

test_that("matching reports rows, not values", {
  expect_equal(seqout:::.match_cell_ids(c("b", "zz", "a"), c("a", "b", "c")), c(2L, NA, 1L))
})

test_that("the column naming most cells is the key", {
  df <- data.frame(
    alias = c("AAAC-1", "x", "y"), barcode = c("AAAC-1", "AAAG-1", "AAAT-1"),
    celltype = c("T", "B", "Mono")
  )
  hit <- seqout:::.locate_cells(c("AAAC-1", "AAAG-1", "AAAT-1"), df)
  expect_equal(names(df)[hit$key], "barcode")
  expect_equal(hit$rows, 1:3)
  out <- join_sidecar(data.frame(row.names = c("AAAC-1", "AAAG-1", "AAAT-1")), df)
  expect_named(out, c("alias", "celltype"))
})

test_that("factor keys and factor annotation join like character ones", {
  df <- data.frame(barcode = factor(c("b", "a")), celltype = factor(c("B", "T")))
  out <- join_sidecar(data.frame(row.names = c("a", "b")), df)
  expect_equal(as.character(out$celltype), c("T", "B"))
})

test_that("an rds data frame keyed by row names joins", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSE1_cell_metadata.rds")
  saveRDS(data.frame(celltype = c("T", "B"), n = 1:2, row.names = c("AAAG-1", "AAAC-1")), path)
  expect_equal(file_role(path), "metadata")
  out <- join_sidecar(data.frame(row.names = c("AAAC-1", "AAAG-1")), seqout:::.read_metadata_file(path))
  expect_named(out, c("celltype", "n"))
  expect_equal(out$celltype, c("B", "T"))
})

test_that("an .rda sidecar gives its data frame, not the matrix saved beside it", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSE1_cell_metadata.rda")
  m <- matrix(runif(4000), 40)
  meta <- data.frame(cell = c("AAAC-1", "AAAG-1"), celltype = c("T", "B"))
  save(m, meta, file = path)
  out <- join_sidecar(data.frame(row.names = c("AAAG-1", "AAAC-1")), seqout:::.read_metadata_file(path))
  expect_equal(out$celltype, c("B", "T"))
})

test_that("row names come first, so they are the key when a column repeats them", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSE1_cell_metadata.rds")
  saveRDS(data.frame(cell = c("A", "B"), celltype = c("T", "B"), row.names = c("A", "B")), path)
  df <- seqout:::.read_metadata_file(path)
  expect_equal(names(df)[1], "row.names")
  expect_named(join_sidecar(data.frame(row.names = c("A", "B")), df), c("cell", "celltype"))
})

test_that("a table matrix reads with its sidecar joined (GSE149614)", {
  dir <- withr::local_tempdir()
  cells <- sprintf("HCC01T_BC%03d", 0:449)
  table <- file.path(dir, "GSE1_HCC.count.txt")
  writeLines(c(
    paste(cells, collapse = "\t"),
    vapply(0:3, function(g) paste(c(paste0("G", g), (g + 0:449) %% 3), collapse = "\t"), "")
  ), table)
  meta <- file.path(dir, "GSE1_HCC.metadata.updated.txt")
  writeLines(c(
    "Cell\tsample\tcelltype",
    paste(cells, "HCC01T", ifelse(0:449 %% 2 == 1, "T/NK", "Myeloid"), sep = "\t")
  ), meta)
  unit <- list(
    label = "x", fmt = "table", sample = NA_character_, platform = NA_character_,
    files = list(local_file(table)), metadata_files = list(local_file(meta))
  )
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  expect_equal(dim(m$X), c(4L, 450L))
  expect_equal(m$obs$celltype[1:2], c("Myeloid", "T/NK"))
  expect_true(all(m$obs$sample == "HCC01T"))
})

test_that("each library takes its own table whatever order they come in (GSE125449)", {
  dir <- withr::local_tempdir()
  sets <- list(
    Set1 = list(cells = sprintf("BC%04d-1", 0:199), label = "one"),
    Set2 = list(cells = sprintf("BC%04d-1", 190:399), label = "two")
  )
  tables <- lapply(names(sets), function(nm) {
    path <- file.path(dir, sprintf("GSE1_%s_samples.txt", nm))
    writeLines(c("Sample\tCell Barcode\tType", paste("S", sets[[nm]]$cells, sets[[nm]]$label, sep = "\t")), path)
    local_file(path)
  })
  for (order in list(1:2, 2:1)) {
    for (nm in names(sets)) {
      unit <- mtx_unit(
        write_triplet(dir, sets[[nm]]$cells, paste0("GSE1_", nm)),
        sample = NA_character_, metadata = tables[order], label = nm
      )
      m <- seqout:::.read_unit(fake_counts(dir), unit)
      expect_true(all(m$obs$Type == sets[[nm]]$label), info = paste(nm, order[1]))
    }
  }
})

test_that("a sidecar for other cells adds no empty columns", {
  dir <- withr::local_tempdir()
  tcr <- file.path(dir, "GSM1_TCRab_annotations.csv")
  writeLines(c("barcode,cdr3", "GGGA-1,CAVR", "GGGC-1,CASS"), tcr)
  unit <- mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1")), metadata = list(local_file(tcr)))
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  expect_equal(ncol(m$obs), 0)
})

test_that("an unusable sidecar never breaks the read", {
  dir <- withr::local_tempdir()
  bad <- file.path(dir, "GSE1_cell_metadata.csv")
  for (content in list(raw(0), as.raw(c(0, 1, 2, 255, 254)), charToRaw("barcode\n"))) {
    writeBin(content, bad)
    unit <- mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1")), metadata = list(local_file(bad)))
    m <- suppressWarnings(seqout:::.read_unit(fake_counts(dir), unit))
    expect_equal(dim(m$X), c(2L, 2L))
    expect_equal(ncol(m$obs), 0)
  }
})

test_that("a missing sidecar file is skipped", {
  dir <- withr::local_tempdir()
  gone <- list(url = file.path(dir, "GSE1_cell_metadata.csv"), role = "metadata", name = "GSE1_cell_metadata.csv")
  unit <- mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1")), metadata = list(gone))
  expect_equal(ncol(seqout:::.read_unit(fake_counts(dir), unit)$obs), 0)
})

make_tar <- function(dir, members, name = "GSM1_CID1.tar.gz") {
  src <- file.path(dir, "src")
  for (member in names(members)) {
    path <- file.path(src, member)
    dir.create(dirname(path), recursive = TRUE, showWarnings = FALSE)
    write_text(path, members[[member]])
  }
  tar_path <- file.path(dir, name)
  withr::with_dir(src, utils::tar(tar_path, list.files(".", recursive = TRUE), compression = "gzip"))
  unlink(src, recursive = TRUE)
  tar_path
}

tar_unit <- function(tar_path, metadata = list()) {
  list(
    label = "GSM1", fmt = "tar", sample = "GSM1", platform = "GPL1",
    files = list(list(url = tar_path, role = "tar", name = basename(tar_path))),
    metadata_files = metadata
  )
}

MTX <- "%%MatrixMarket matrix coordinate integer general\n2 3 3\n1 1 5\n2 2 7\n1 3 1\n"
# GSE176078: one directory per sample, annotation inside
WU <- list(
  "CID1/count_matrix_sparse.mtx" = MTX,
  "CID1/count_matrix_barcodes.tsv" = "CID1_AAAC\nCID1_AAAG\nCID1_AAAT\n",
  "CID1/count_matrix_genes.tsv" = "G1\nG2\n",
  "CID1/metadata.csv" = paste0(
    ",orig.ident,celltype_major\nCID1_AAAC,CID1,T-cells\n",
    "CID1_AAAG,CID1,B-cells\nCID1_AAAT,CID1,Myeloid\n"
  )
)

test_that("a tar reads with the annotation packed inside it (GSE176078)", {
  dir <- withr::local_tempdir()
  m <- seqout:::.read_unit(fake_counts(dir), tar_unit(make_tar(dir, WU)))
  expect_equal(dim(m$X), c(2L, 3L))
  expect_equal(m$fmt, "10x_mtx")
  expect_equal(m$obs$celltype_major, c("T-cells", "B-cells", "Myeloid"))
  expect_true(all(m$obs$orig.ident == "CID1"))
})

test_that("a tar unit keeps its GSM and platform", {
  dir <- withr::local_tempdir()
  counts <- fake_counts(dir)
  inner <- seqout:::.expand_tar(counts, tar_unit(make_tar(dir, WU)))
  expect_equal(inner$sample, "GSM1")
  expect_equal(inner$platform, "GPL1")
  m <- seqout:::.read_unit(counts, inner)
  expect_equal(m$sample, "GSM1")
  expect_equal(m$accession, "GSM1")
})

test_that("a tar keeps series-level annotation from outside it", {
  dir <- withr::local_tempdir()
  outside <- file.path(dir, "GSE1_cell_annotation.csv")
  writeLines(c("cell,lineage", "CID1_AAAC,Immune", "CID1_AAAT,Immune", "CID9_AAAC,Epi"), outside)
  unit <- tar_unit(make_tar(dir, WU[1:3]), list(local_file(outside)))
  counts <- fake_counts(dir)
  expect_equal(unit_metadata(seqout:::.expand_tar(counts, unit)), "GSE1_cell_annotation.csv")
  expect_equal(seqout:::.read_unit(counts, unit)$obs$lineage, c("Immune", NA, "Immune"))
})

test_that("a tar merges inner and outer annotation without repeating a file", {
  dir <- withr::local_tempdir()
  outside <- file.path(dir, "GSE1_cell_annotation.csv")
  writeLines(c("cell,lineage", "CID1_AAAC,Immune"), outside)
  unit <- tar_unit(make_tar(dir, WU), list(local_file(outside)))
  counts <- fake_counts(dir)
  # the second expansion reuses the extracted directory
  for (i in 1:2) {
    expect_equal(
      # the path in the archive names a member, as in the Python client
      unit_metadata(seqout:::.expand_tar(counts, unit)), c("CID1/metadata.csv", "GSE1_cell_annotation.csv")
    )
  }
  expect_true(all(c("celltype_major", "lineage") %in% names(seqout:::.read_unit(counts, unit)$obs)))
})

test_that("a tar without annotation reads clean (GSE208308)", {
  dir <- withr::local_tempdir()
  members <- list(
    "YX296/matrix.mtx" = MTX, "YX296/barcodes.tsv" = "AAAC-1\nAAAG-1\nAAAT-1\n",
    "YX296/features.tsv" = "G1\tG1\nG2\tG2\n"
  )
  m <- seqout:::.read_unit(fake_counts(dir), tar_unit(make_tar(dir, members)))
  expect_equal(dim(m$X), c(2L, 3L))
  expect_equal(ncol(m$obs), 0)
})

test_that("a loosely named table inside a tar is annotation", {
  dir <- withr::local_tempdir()
  members <- list(
    "s/matrix.mtx" = MTX, "s/barcodes.tsv" = "AAAC-1\nAAAG-1\nAAAT-1\n",
    "s/features.tsv" = "G1\tG1\nG2\tG2\n",
    "s/cell_info.txt" = "Cell\tType\nAAAC-1\tT\nAAAG-1\tB\nAAAT-1\tNK\n"
  )
  m <- seqout:::.read_unit(fake_counts(dir), tar_unit(make_tar(dir, members)))
  expect_equal(m$obs$Type, c("T", "B", "NK"))
})

test_that("an .RData workspace reads as its largest matrix-like object (GSE156625)", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  counts <- Matrix::sparseMatrix(
    i = c(1, 2, 1), j = c(1, 2, 3), x = c(5, 7, 1),
    dimnames = list(c("G1", "G2"), c("c1", "c2", "c3"))
  )
  note <- "a small object saved beside the matrix"
  path <- file.path(dir, "GSE1_integrated.RData")
  save(note, counts, file = path)
  expect_equal(file_role(path), "rds")
  parsed <- seqout:::.read_rds(path)
  expect_equal(dim(obs_by_var(parsed)), c(3L, 2L))
  expect_equal(rownames(parsed$obs), c("c1", "c2", "c3"))

  # GEO serves it gzipped again
  gz <- paste0(path, ".gz")
  con <- gzfile(gz, "wb")
  writeBin(readBin(path, "raw", file.size(path)), con)
  close(con)
  expect_equal(dim(seqout:::.read_rds(gz)$X), c(3L, 2L))
})

test_that("a gzipped h5ad reads, its obs included (GSE156625)", {
  skip_if_not_installed("hdf5r")
  dir <- withr::local_tempdir()
  gz <- file.path(dir, "GSE1_scanpyobj.h5ad.gz")
  src <- test_path("fixtures", "lzf.h5ad")
  con <- gzfile(gz, "wb")
  writeBin(readBin(src, "raw", file.size(src)), con)
  close(con)

  plain <- tryCatch(suppressWarnings(seqout:::.read_h5ad(src)), error = function(e) NULL)
  skip_if(is.null(plain), "this HDF5 build cannot decode the fixture")
  zipped <- suppressWarnings(seqout:::.read_h5ad(gz))
  expect_equal(dim(zipped$X), dim(plain$X))
  expect_equal(zipped$obs, plain$obs)
  # the decompressed sibling is reused, not rewritten
  sibling <- file.path(dir, "GSE1_scanpyobj.h5ad")
  stamp <- file.mtime(sibling)
  suppressWarnings(seqout:::.read_h5ad(gz))
  expect_equal(file.mtime(sibling), stamp)
  expect_equal(seqout:::.gunzip_beside(src), src)
})

test_that("a legacy h5ad reads its compound obs and decodes its categoricals (GSE156625)", {
  skip_if_not_installed("hdf5r")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSE1_scanpyobj.h5ad")
  h5 <- hdf5r::H5File$new(path, mode = "w")
  h5[["obs"]] <- data.frame(
    index = c("AAAC-1", "AAAG-1", "AAAT-1"), n_genes = c(10L, 20L, 30L),
    louvain = c(1L, 0L, 1L), NormalvsTumor = c(0L, 0L, 1L), stringsAsFactors = FALSE
  )
  h5[["var"]] <- data.frame(index = c("G1", "G2"), n_cells = c(3L, 2L), stringsAsFactors = FALSE)
  h5[["X"]] <- matrix(c(1, 0, 2, 0, 3, 4), nrow = 2)
  uns <- h5$create_group("uns")
  uns[["louvain_categories"]] <- c("Hepatocyte", "T cell")
  uns[["NormalvsTumor_categories"]] <- c("Normal", "Tumor")
  h5$close_all()

  parsed <- seqout:::.read_h5ad(path)
  expect_equal(rownames(parsed$obs), c("AAAC-1", "AAAG-1", "AAAT-1"))
  expect_equal(parsed$obs$louvain, c("T cell", "Hepatocyte", "T cell"))
  expect_equal(parsed$obs$NormalvsTumor, c("Normal", "Normal", "Tumor"))
  expect_equal(parsed$obs$n_genes, c(10L, 20L, 30L))
  expect_equal(rownames(parsed$var), c("G1", "G2"))
  expect_equal(dim(obs_by_var(parsed)), c(3L, 2L))

  unit <- list(
    label = "x", fmt = "h5ad", sample = NA_character_, platform = NA_character_,
    files = list(list(url = path, role = "h5ad", name = basename(path))), metadata_files = list()
  )
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  expect_equal(dim(m$X), c(2L, 3L))
  expect_equal(m$obs$louvain, c("T cell", "Hepatocyte", "T cell"))
})

test_that("a cut-off gzip is refused rather than cached half-decompressed", {
  dir <- withr::local_tempdir()
  whole <- file.path(dir, "whole.h5ad.gz")
  con <- gzfile(whole, "wb")
  writeBin(as.raw(sample(0:255, 200000, replace = TRUE)), con)
  close(con)
  cut <- file.path(dir, "cut.h5ad.gz")
  writeBin(readBin(whole, "raw", file.size(whole) %/% 2), cut)

  expect_error(seqout:::.gunzip_beside(cut), "truncated")
  expect_false(file.exists(file.path(dir, "cut.h5ad")))
  expect_equal(list.files(dir, pattern = "^gunzip"), character(0))
  expect_equal(file.size(seqout:::.gunzip_beside(whole)), 200000)
})

test_that("a file that is neither rds nor a workspace keeps the original error", {
  dir <- withr::local_tempdir()
  path <- file.path(dir, "GSE1_broken.rds")
  writeLines("not an R object", path)
  expect_error(seqout:::.read_rds(path))
})

sample_rows <- function(...) {
  rows <- tibble::tibble(...)
  rows$characteristics <- rep(list(NULL), nrow(rows))
  rows
}

as_matrix <- function(m, sample = m$sample) {
  # what .bind_units() leaves for a lone unit: obs$sample is the unit's label
  m$obs$sample <- if (is.na(sample)) "GSE1" else sample
  m
}

test_that("an unannotated sample gets its GEO characteristics", {
  # GSE208308, GSE222791, GSE166635, GSE249843
  dir <- withr::local_tempdir()
  rows <- data.frame(accession = "GSM1", title = "scRNAseq-296", tissue = "biopsy of HCC", age = "61")
  local_mocked_bindings(.sample_rows = function(counts) rows)
  m <- seqout:::.read_unit(fake_counts(dir), mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1"))))
  out <- seqout:::.attach_sample_metadata(as_matrix(m), fake_counts(dir))$obs
  expect_equal(out$tissue, rep("biopsy of HCC", 2))
  expect_equal(out$age, rep("61", 2))
  expect_equal(out$title, rep("scRNAseq-296", 2))
  expect_equal(out$sample, rep("GSM1", 2))
})

test_that("per-cell values win over sample-level ones", {
  dir <- withr::local_tempdir()
  local_mocked_bindings(.sample_rows = function(counts) {
    data.frame(accession = "GSM1", title = "t", tissue = "liver")
  })
  meta <- file.path(dir, "GSE1_cell_metadata.csv")
  writeLines(c("b,tissue", "AAAC-1,tumour core"), meta)
  unit <- mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1")), metadata = list(local_file(meta)))
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  out <- seqout:::.attach_sample_metadata(as_matrix(m), fake_counts(dir))$obs
  expect_equal(out$tissue, c("tumour core", NA))
  expect_equal(out$title, c("t", "t"))
})

test_that("a pooled matrix maps cells to GSMs through the deposited sample column", {
  # GSE125449, GSE151530: the per-cell sample id is a GSM's title
  dir <- withr::local_tempdir()
  local_mocked_bindings(.sample_rows = function(counts) {
    data.frame(
      accession = c("GSM10", "GSM11", "GSM12"),
      title = c("S02_P01_LCP21", "S07_P02_LCP28", "S99_unused"),
      `cancer type` = c("HCC", "iCCA", "HCC"), check.names = FALSE
    )
  })
  meta <- file.path(dir, "GSE1_samples.txt")
  writeLines(c(
    "Sample\tCell Barcode\tType", "S02_P01_LCP21\tAAAC-1\tCAF",
    "S07_P02_LCP28\tAAAG-1\tTEC", "S02_P01_LCP21\tAAAT-1\tCAF"
  ), meta)
  cells <- c("AAAC-1", "AAAG-1", "AAAT-1", "AACA-1")
  unit <- mtx_unit(write_triplet(dir, cells, "GSE1"), sample = NA_character_, metadata = list(local_file(meta)), label = "GSE1")
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  out <- seqout:::.attach_sample_metadata(as_matrix(m), fake_counts(dir))$obs
  expect_equal(rownames(out), cells)
  expect_equal(out$sample, c("GSM10", "GSM11", "GSM10", NA))
  expect_equal(out[["cancer type"]], c("HCC", "iCCA", "HCC", NA))
  expect_equal(out$Type, c("CAF", "TEC", "CAF", NA))
})

test_that("a sample id in the title brackets maps cells to GSMs", {
  # GSE178341: "... from patient C103_T [C103_T_1_1_0_c1_v2]", batchID per cell
  rows <- data.frame(
    accession = c("GSM10", "GSM11"),
    title = c("CRC from patient C103_T [C103_T_1_1_0_c1_v2]", "CRC from patient C103_T [C103_T_1_1_3_c1_v2] "),
    site = c("left", "right")
  )
  m <- list(obs = data.frame(
    batchID = c("C103_T_1_1_0_c1_v2", "C103_T_1_1_3_c1_v2", "C103_T_1_1_0_c1_v2"),
    sample = "GSE1", row.names = c("c1", "c2", "c3")
  ))
  expect_equal(seqout:::.cells_to_gsm(m, rows)$obs$sample, c("GSM10", "GSM11", "GSM10"))
})

test_that(".match_gsm reads a bracketed title tail", {
  rows <- function(...) data.frame(accession = paste0("GSM", seq_along(c(...))), title = c(...))
  # the whole title wins before its bracketed tail is tried
  expect_equal(seqout:::.match_gsm(c("a [x]", "b [y]"), rows("a [x]", "b [y]")), c("GSM1", "GSM2"))
  expect_equal(seqout:::.match_gsm(c("y", "x"), rows("a [x]", "b [y]")), c("GSM2", "GSM1"))
  # one technology tag for every sample names none of them
  expect_null(seqout:::.match_gsm("scRNA-seq", rows("a [scRNA-seq]", "b [scRNA-seq]")))
  # brackets in the middle of a title are prose, not an id
  expect_null(seqout:::.match_gsm(c("x", "y"), rows("a [x] rep1", "b [y] rep2")))
  expect_null(seqout:::.match_gsm("x", rows("a", "b")))
  expect_equal(seqout:::.match_gsm(c("x1", "X2"), rows("a [X1]", "b [x2]")), c("GSM1", "GSM2"))
  expect_equal(seqout:::.match_gsm("y", rows(NA, "b [y]")), "GSM2")
})

test_that("a cell type column is not mistaken for a sample column", {
  # two GSMs share the title "T cells": the value names no single sample
  rows <- data.frame(accession = c("GSM10", "GSM11", "GSM12"), title = c("T cells", "T cells", "x"))
  m <- list(
    X = matrix(0, 1, 3, dimnames = list("G1", c("c1", "c2", "c3"))),
    obs = data.frame(type = c("T cells", "T cells", "B"), sample = "GSE1", row.names = c("c1", "c2", "c3"))
  )
  expect_null(seqout:::.cells_to_gsm(m, rows))
})

test_that("a column with one value per cell is left to the column-name mapping", {
  rows <- data.frame(accession = c("GSM10", "GSM11"), title = c("a", "b"))
  m <- list(obs = data.frame(id = c("a", "b"), sample = "GSE1", row.names = c("c1", "c2")))
  expect_null(seqout:::.cells_to_gsm(m, rows))
})

test_that("Seurat and SingleCellExperiment carry the joined annotation", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("SingleCellExperiment")
  dir <- withr::local_tempdir()
  meta <- file.path(dir, "GSE1_cell_metadata.tsv.gz")
  write_text(meta, "barcode\tcell_type\tdonor\nAAAC-1\tHepatocyte\tP1\nAAAG-1\tCD8 T\tP2\n", gz = TRUE)
  unit <- mtx_unit(write_triplet(dir, c("AAAC-1", "AAAG-1", "AAAT-1")), metadata = list(local_file(meta)))
  m <- seqout:::.read_unit(fake_counts(dir), unit)

  obj <- Seqout2Seurat(m)
  expect_equal(unname(obj$cell_type), c("Hepatocyte", "CD8 T", NA))
  expect_equal(unname(obj$donor), c("P1", "P2", NA))
  sce <- Seqout2SCE(m)
  expect_equal(SummarizedExperiment::colData(sce)$cell_type, c("Hepatocyte", "CD8 T", NA))
  expect_equal(colnames(sce), c("AAAC-1", "AAAG-1", "AAAT-1"))
})

test_that("the gene symbol beside an Ensembl id reaches the Seurat assay", {
  skip_if_not_installed("SeuratObject")
  dir <- withr::local_tempdir()
  files <- write_triplet(dir, c("AAAC-1", "AAAG-1", "AAAT-1"))
  # Seurat rewrites the underscore in a feature name, but the symbols still line up
  writeLines(c("ENSG_1\tCD3E\tGene Expression", "ENSG_2\tMS4A1\tGene Expression"), files[[3]]$url)
  m <- seqout:::.read_unit(fake_counts(dir), mtx_unit(files))
  expect_equal(m$var$symbol, c("CD3E", "MS4A1"))

  expect_warning(obj <- Seqout2Seurat(m), "underscores")
  features <- obj[["RNA"]][[]]
  expect_equal(features$symbol, c("CD3E", "MS4A1"))
  expect_equal(rownames(features), rownames(obj))
  skip_if_not_installed("SingleCellExperiment")
  expect_equal(SummarizedExperiment::rowData(Seqout2SCE(m))$symbol, c("CD3E", "MS4A1"))
})

test_that("a sample title is tried on every column before any characteristic", {
  # sorted populations: "T cell" is a GSM's characteristic and a predicted label
  rows <- data.frame(
    accession = c("GSM10", "GSM11"), title = c("donorA", "donorB"),
    `cell type` = c("T cell", "B cell"), check.names = FALSE
  )
  m <- list(obs = data.frame(
    predicted = c("T cell", "B cell", "T cell"), orig.ident = c("donorB", "donorB", "donorA"),
    sample = "GSE1", row.names = c("c1", "c2", "c3")
  ))
  expect_equal(seqout:::.cells_to_gsm(m, rows)$obs$sample, c("GSM11", "GSM11", "GSM10"))
})

BC <- c("AAACCTGAGATCGATA", "AAACCTGAGCAGGTCA", "AAACCTGCATGCTAGT")

test_that("a table with no barcodes has no library tag", {
  expect_null(seqout:::.by_library_tag(c("c1", "c2"), c("k1", "k2")))
})

test_that("no tag is chosen when none names these cells", {
  keys <- c(paste0("A_", BC[1], "-1"), paste0("B_", BC[1], "-1"))
  expect_null(seqout:::.by_library_tag(paste0(BC[2], "-1"), keys))
})

test_that("cells without a barcode never match a placeholder", {
  cells <- c("cell_1", paste0(BC[1], "-1"))
  keys <- c("row_1", paste0("HC1_", BC[1], "-1"), paste0("HC1_", BC[2], "-1"))
  expect_equal(seqout:::.match_cell_ids(cells, keys), c(NA, 2L))
})

test_that("every wrapping of a barcode matches its bare form", {
  forms <- list(
    c("HC1_%s-1", "%s-1"), c("g001_%s", "%s-1"), c("%s-1_3", "%s-1"), c("HTO3_%s.1", "%s-1"),
    c("%s-1-1", "%s.1.1"), c("lib2:%sx", "%s"), c("%s", "GSM1_%s-1")
  )
  for (f in forms) {
    expect_equal(
      seqout:::.match_cell_ids(sprintf(f[2], rev(BC)), sprintf(f[1], BC)), 3:1,
      info = f[1]
    )
  }
})

test_that("the larger of two libraries in a table is the one joined", {
  # 40 cells of library A, annotated beside 400 of library B that share 2 barcodes
  set.seed(1)
  codes <- unique(replicate(438, paste(sample(c("A", "C", "G", "T"), 16, replace = TRUE), collapse = "")))
  ours <- codes[1:40]
  theirs <- codes[39:length(codes)]
  df <- data.frame(
    cell = c(paste0("B_", theirs, "-1"), paste0("A_", ours, "-1")),
    type = c(rep("other", length(theirs)), rep("mine", length(ours)))
  )
  obs <- data.frame(row.names = paste0(ours, "-1"))
  expect_equal(join_sidecar(obs, df)$type, rep("mine", 40))
})

unit_formats <- function(units) vapply(units, function(u) u$fmt, "")
unit_labels <- function(units) vapply(units, function(u) u$label, "")
unit_files <- function(u) vapply(u$files, function(f) f$name, "")

test_that("a matrix named after its cell and gene files is one unit (GSE132044)", {
  names <- as.vector(outer(
    c("cell.tsv.gz", "count_matrix.mtx.gz", "gene.tsv.gz"), c("cortex_mm10", "pbmc_hg38"),
    function(part, stem) paste0("GSE132044_", stem, "_", part)
  ))
  units <- meta_units(c(names, "GSE132044_HEK293_PBMC_TPM_bulk.tsv.gz"))
  triplets <- Filter(function(u) u$fmt == "10x_mtx", units)
  expect_equal(unit_labels(triplets), c("gse132044_cortex_mm10_count", "gse132044_pbmc_hg38_count"))
  expect_equal(unname(vapply(triplets[[2]]$files, function(f) f$role, "")), c("mtx", "barcodes", "features"))
  expect_equal(unname(unit_files(triplets[[2]])), c(
    "GSE132044_pbmc_hg38_count_matrix.mtx.gz", "GSE132044_pbmc_hg38_cell.tsv.gz",
    "GSE132044_pbmc_hg38_gene.tsv.gz"
  ))
  # the cell and gene files belong to the triplet
  expect_equal(
    unit_labels(Filter(function(u) u$fmt == "table", units)),
    "GSE132044_HEK293_PBMC_TPM_bulk.tsv.gz"
  )
})

test_that("a MatrixMarket table takes its named cell and gene files (GSE178430)", {
  units <- meta_units(c(
    "GSE178430_PBMCs_isolate_scRNAseq_cellMeta.txt.gz",
    "GSE178430_PBMCs_isolate_scRNAseq_counts.txt.gz",
    "GSE178430_PBMCs_isolate_scRNAseq_geneNames.txt.gz"
  ))
  expect_equal(unit_formats(units), "10x_mtx")
  expect_equal(units[[1]]$label, "GSE1")
  # the cell file is annotation too
  expect_equal(unit_metadata(units[[1]]), "GSE178430_PBMCs_isolate_scRNAseq_cellMeta.txt.gz")
})

test_that("a table without exactly one cell and one gene file stays a table", {
  for (names in list(
    c("GSE1_counts.txt.gz", "GSE1_cells.txt.gz"),
    c("GSE1_counts.txt.gz", "GSE1_cells.txt.gz", "GSE1_gene_ids.txt.gz", "GSE1_gene_names.txt.gz"),
    c("GSE1_a_counts.txt.gz", "GSE1_b_cells.txt.gz", "GSE1_b_genes.txt.gz")
  )) {
    expect_false("10x_mtx" %in% unit_formats(meta_units(names)), info = names[1])
  }
})

test_that("a matrix takes 10x-named cell and gene files only when they are spare", {
  units <- meta_units(c("GSE1_counts.txt.gz", "GSE1_barcodes.txt.gz", "GSE1_genes.txt.gz"))
  expect_equal(unit_formats(units), "10x_mtx")

  units <- meta_units(
    c("GSM1.txt.gz", "GSM1_matrix.mtx.gz", "GSM1_barcodes.tsv.gz", "GSM1_features.tsv.gz"),
    sample = "GSM1"
  )
  triplet <- Filter(function(u) u$fmt == "10x_mtx", units)
  expect_length(triplet, 1)
  expect_equal(sort(unname(unit_files(triplet[[1]]))), c(
    "GSM1_barcodes.tsv.gz", "GSM1_features.tsv.gz", "GSM1_matrix.mtx.gz"
  ))
})

named_triplet_read <- function(dir, matrix) {
  cells <- paste0("Untreated_CD19_", strrep(c("a", "c", "g"), 12), 0:2)
  paths <- file.path(dir, paste0("GSE1_x_", c("counts.txt", "cellMeta.txt", "geneNames.txt")))
  writeLines(matrix, paths[1])
  writeLines(c("cellBarcode\tCellType", paste0(cells, "\tCD19")), paths[2])
  writeLines(c("LOC1", "MIR2"), paths[3])
  files <- do.call(rbind, lapply(paths, function(p) {
    tibble::tibble(
      url = p, role = file_role(p), sample = NA_character_, platform = NA_character_,
      member = NA_character_, name = basename(p)
    )
  }))
  units <- seqout:::.group_units(files, "GSE1")
  expect_equal(unit_formats(units), "10x_mtx")
  list(cells = cells, m = seqout:::.read_unit(fake_counts(dir), units[[1]]))
}

test_that("a MatrixMarket table reads with names and annotation", {
  skip_if_not_installed("Matrix")
  got <- named_triplet_read(withr::local_tempdir(), c(
    "%%MatrixMarket matrix coordinate integer general", "2 3 3", "1 1 5", "2 2 7", "1 3 2"
  ))
  expect_equal(dim(got$m$X), c(2L, 3L))
  # the header of the cell file is not a cell
  expect_equal(colnames(got$m$X), got$cells)
  expect_equal(rownames(got$m$X), c("LOC1", "MIR2"))
  expect_equal(got$m$obs$CellType, rep("CD19", 3))
  expect_equal(unname(as.matrix(got$m$X)), rbind(c(5, 0, 2), c(0, 7, 0)))
})

test_that("a dense table grouped by name still reads as a table", {
  got <- named_triplet_read(withr::local_tempdir(), c("gene\tc1\tc2", "LOC1\t5\t0", "MIR2\t0\t7"))
  expect_equal(dim(got$m$X), c(2L, 2L))
  expect_equal(rownames(got$m$X), c("LOC1", "MIR2"))
})

test_that("antibody counts do not outrank the genes (GSE190570, GSE205320)", {
  for (names in list(
    c("GSE190570_Antibodies_Raw.csv.gz", "GSE190570_Genes_Raw.csv.gz"),
    c("GSE205320_Ab_raw.csv.gz", "GSE205320_Genes_raw.csv.gz")
  )) {
    units <- meta_units(names)
    expect_equal(unit_labels(Filter(function(u) isTRUE(u$preferred), units)), names[2])
  }
})

test_that("a Rhapsody unit reads cells from rows and joins its VDJ table (GSE330122)", {
  dir <- withr::local_tempdir()
  banner <- c("####################", "## BD Rhapsody Targeted Analysis Pipeline", "####")
  counts <- file.path(dir, "GSM1_p_DBEC_MolsPerCell.csv")
  writeLines(c(banner, "Cell_Index,AIM2,ANXA5,BAX", "7980333,0,37,1", "6050742,2,0,9"), counts)
  vdj <- file.path(dir, "GSM1_p_VDJ_perCell.csv")
  writeLines(c(banner, "Cell_Index,TCR_Paired_Chains", "6050742,True", "7980333,False"), vdj)
  files <- do.call(rbind, lapply(c(counts, vdj), function(p) {
    tibble::tibble(
      url = p, role = file_role(p), sample = "GSM1", platform = NA_character_,
      member = NA_character_, name = basename(p)
    )
  }))
  units <- seqout:::.group_units(files, "GSE1")
  expect_equal(unit_formats(units), "table")
  expect_length(units[[1]]$metadata_files, 1)
  m <- seqout:::.read_unit(fake_counts(dir), units[[1]])
  expect_equal(colnames(m$X), c("7980333", "6050742"))
  expect_equal(rownames(m$X), c("AIM2", "ANXA5", "BAX"))
  expect_equal(as.character(m$obs$TCR_Paired_Chains), c("False", "True"))
  expect_equal(unname(as.matrix(m$X)), cbind(c(0, 37, 1), c(2, 0, 9)))
})

test_that("a numeric column other than Cell_Index never names cells", {
  df <- data.frame(row = 1:3, type = c("a", "b", "c"))
  expect_null(seqout:::.locate_cells(c("1", "2", "3"), df))
  names(df)[1] <- "Cell_Index"
  expect_equal(seqout:::.locate_cells(c("1", "2", "3"), df)$n, 3)
})

test_that("dots for dashes is tried only when one side has none", {
  cells <- c("AAACCTGAGATCGATA.1", "AAACCTGAGCAGGTCA.1")
  keys <- c("AAACCTGAGCAGGTCA-1", "AAACCTGAGATCGATA-1")
  expect_equal(seqout:::.match_cell_ids(cells, keys), c(2L, 1L))
  # both sides dotted: the dots mean something, so nothing is folded
  expect_equal(
    seqout:::.match_cell_ids(c("s.1_AAAC", "s.2_AAAG"), c("s-1_AAAC", "s.2_AAAG")),
    c(NA, 2L)
  )
})

test_that("a missing key does not stop the bare-barcode comparison", {
  keys <- c("HC1_AAACCTGAGATCGATA-1", NA, "HC1_AAACCTGAGCAGGTCA-1")
  expect_equal(
    seqout:::.match_cell_ids(c("AAACCTGAGATCGATA-1", "AAACCTGAGCAGGTCA-1"), keys),
    c(1L, 3L)
  )
})

test_that("cell metadata beside a named triplet does not cost the matrix", {
  for (extra in c("pbmc_cell_metadata.tsv.gz", "pbmc_cells_meta.tsv.gz")) {
    units <- meta_units(c("pbmc_count_matrix.mtx.gz", "pbmc_cell.tsv.gz", "pbmc_gene.tsv.gz", extra))
    triplet <- Filter(function(u) u$fmt == "10x_mtx", units)
    expect_length(triplet, 1)
    expect_equal(unname(unit_files(triplet[[1]])), c("pbmc_count_matrix.mtx.gz", "pbmc_cell.tsv.gz", "pbmc_gene.tsv.gz"))
    expect_true(extra %in% unit_metadata(triplet[[1]]))
  }
})

test_that("a cell file and a gene file go to one matrix only", {
  units <- meta_units(c("GSE1_counts.txt.gz", "GSE1_counts.mtx.gz", "GSE1_cells.tsv.gz", "GSE1_genes.tsv.gz"))
  triplets <- Filter(function(u) u$fmt == "10x_mtx", units)
  # the real .mtx, whichever is listed first. The table stays a table
  expect_equal(unname(vapply(triplets, function(u) u$files[[1]]$name, "")), "GSE1_counts.mtx.gz")
  expect_equal(unit_labels(Filter(function(u) u$fmt == "table", units)), "GSE1_counts.txt.gz")
})

test_that("of a standard and a named triplet the standard one is preferred", {
  units <- meta_units(c(
    "pbmc_counts.txt.gz", "pbmc_cell_info.txt", "pbmc_gene_names.txt",
    "pbmc_matrix.mtx.gz", "pbmc_barcodes.tsv.gz", "pbmc_features.tsv.gz"
  ))
  preferred <- Filter(function(u) isTRUE(u$preferred), units)
  expect_length(preferred, 1)
  expect_true("pbmc_matrix.mtx.gz" %in% unit_files(preferred[[1]]))
})

test_that("named triplets are labelled without the extension", {
  names <- as.vector(outer(c(".mtx.gz", "_cells.tsv.gz", "_genes.tsv.gz"), c("a", "b"), function(part, s) paste0(s, part)))
  expect_equal(unit_labels(meta_units(names)), c("a", "b"))
})

test_that("cell and gene files R wrote give names without their quotes", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  paths <- file.path(dir, paste0("y_", c("counts.mtx", "cells.txt", "genes.txt")))
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "2 2 2", "1 1 5", "2 2 7"), paths[1])
  writeLines(c('"cell" "cluster"', '"AAACCTGAGAAGGCCT-1" "T"', '"AAACCTGAGACAGACC-1" "B"'), paths[2])
  writeLines(c('"GeneA"', '"GeneB"'), paths[3])
  m <- seqout:::.read_10x_mtx(paths[1], paths[2], paths[3])
  expect_equal(rownames(m$obs), c("AAACCTGAGAAGGCCT-1", "AAACCTGAGACAGACC-1"))
  expect_equal(rownames(m$var), c("GeneA", "GeneB"))
})

test_that("two CellRanger directories in one tar stay two units", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  src <- file.path(dir, "src")
  for (s in c("S1", "S2")) {
    d <- file.path(src, s, "filtered_feature_bc_matrix")
    dir.create(d, recursive = TRUE)
    writeLines(c("%%MatrixMarket matrix coordinate integer general", "1 1 1", "1 1 5"), file.path(d, "matrix.mtx"))
    writeLines(paste0(s, "cell"), file.path(d, "barcodes.tsv"))
    writeLines("G1\tG1", file.path(d, "features.tsv"))
  }
  tar_path <- file.path(dir, "GSE1_RAW.tar")
  withr::with_dir(src, utils::tar(tar_path, files = c("S1", "S2")))
  seen <- NULL
  group <- seqout:::.group_units
  local_mocked_bindings(.group_units = function(files, ...) {
    seen <<- files
    group(files, ...)
  }, .package = "seqout")
  unit <- list(
    label = "GSE1_RAW.tar", fmt = "tar", sample = NA_character_, platform = NA_character_,
    files = list(list(url = tar_path, role = "tar", name = basename(tar_path))), metadata_files = list()
  )
  suppressMessages(seqout:::.expand_tar(fake_counts(dir), unit))
  expect_equal(sort(unique(group_key(seen$name))), c("s1/filtered_feature_bc_matrix", "s2/filtered_feature_bc_matrix"))
})

tenx_dir <- function(dir, name = "cart1 filtered_feature_bc_matrix") {
  d <- file.path(dir, name)
  dir.create(d, recursive = TRUE)
  writeLines(c("%%MatrixMarket matrix coordinate integer general", "1 1 1", "1 1 5"), file.path(d, "matrix.mtx"))
  writeLines("AAAC", file.path(d, "barcodes.tsv"))
  writeLines("G1\tG1", file.path(d, "features.tsv"))
  name
}

archive_unit <- function(path, sample = NA_character_) {
  list(
    label = basename(path), fmt = "tar", sample = sample, platform = NA_character_,
    files = list(list(url = path, role = "tar", name = basename(path))), metadata_files = list()
  )
}

test_that("a zip reads as a tar does", {
  # GSE187438: one zip of a CellRanger directory for each GSM
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  src <- file.path(dir, "src")
  member <- tenx_dir(src)
  zip_path <- file.path(dir, "GSM1_cart1_filtered_feature_bc_matrix.zip")
  withr::with_dir(src, utils::zip(zip_path, member, flags = "-rq"))
  expect_equal(file_role(zip_path), "tar")
  inner <- seqout:::.expand_tar(fake_counts(dir), archive_unit(zip_path, "GSM1"))
  expect_equal(c(inner$fmt, inner$sample), c("10x_mtx", "GSM1"))
})

test_that("a zip inside a tar gives its GSM to the unit", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  src <- file.path(dir, "src")
  member <- tenx_dir(src)
  withr::with_dir(src, utils::zip("GSM7_cart1_filtered_feature_bc_matrix.zip", member, flags = "-rq"))
  tar_path <- file.path(dir, "GSE1_RAW.tar")
  withr::with_dir(src, utils::tar(tar_path, files = "GSM7_cart1_filtered_feature_bc_matrix.zip"))
  inner <- seqout:::.expand_tar(fake_counts(dir), archive_unit(tar_path))
  expect_equal(c(inner$fmt, inner$sample), c("10x_mtx", "GSM7"))
})

test_that("series-level files of one rank are all preferred", {
  # GSE168940: one CellRanger .h5 for each patient, and no file on a GSM
  rows <- function(names, sample = NA_character_) {
    tibble::tibble(
      url = names, name = names, role = file_role(names), sample = sample,
      platform = NA_character_, member = NA_character_
    )
  }
  series <- c("GSE1_pt1-filtered_feature_bc_matrix.h5", "GSE1_pt2-filtered_feature_bc_matrix.h5", "GSE1_seurat.rds.gz")
  units <- seqout:::.group_units(rows(series), "GSE1", "rna")
  preferred <- function(us, field) {
    vapply(Filter(function(u) isTRUE(u$preferred), us), function(u) u[[field]], character(1))
  }
  fmt_of <- function(us) preferred(us, "fmt")
  expect_equal(fmt_of(units), c("10x_h5", "10x_h5"))

  # GSE125881: the samples have clonotype tables only
  units <- seqout:::.group_units(rows(c("GSE1_RAW.tar", "GSE1_raw.expMatrix.csv.gz")), "GSE1", "rna")
  expect_equal(fmt_of(units), "table")

  # beside per-sample files they are the same data again
  mixed <- rbind(rows("GSM1_a.h5", "GSM1"), rows(series))
  units <- seqout:::.group_units(mixed, "GSE1", "rna")
  expect_equal(preferred(units, "sample"), "GSM1")
})

test_that("a matrix takes the name files of its lengths", {
  # GSE207192: four matrices, a gene file for each, one cell file for each pair
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  mm <- "%%MatrixMarket matrix coordinate integer general"
  texts <- list(
    GSE1_Post_scRNA_Raw_Counts.mtx = c(mm, "2 4 3", "1 1 5", "2 2 7", "1 4 1"),
    GSE1_Post_ADT_Raw_Counts.mtx = c(mm, "1 4 2", "1 1 5", "1 4 1"),
    GSE1_Post_scRNA_Raw_Counts_features_rownames.csv = c("RNAfeatures", "G1", "G2"),
    GSE1_Post_scADT_Raw_Counts_features_rownames.csv = c("ADTfeatures", "CD3E"),
    GSE1_Post_scADT_and_scRNA_Raw_Counts_cells_colnames.csv = c("Cells", "A", "B", "C", "D")
  )
  paths <- file.path(dir, names(texts))
  Map(writeLines, texts, paths)
  files <- tibble::tibble(
    url = paths, name = names(texts), role = file_role(names(texts)), sample = NA_character_,
    platform = NA_character_, member = NA_character_
  )
  units <- seqout:::.group_units(files, "GSE1", "rna")
  labels <- vapply(units, function(u) u$label, character(1))
  expect_equal(labels[vapply(units, function(u) isTRUE(u$preferred), logical(1))], "GSE1_Post_scRNA_Raw_Counts.mtx")
  dims <- lapply(units[order(labels)], function(u) dim(seqout:::.read_unit(fake_counts(dir), u)$X))
  expect_equal(dims, list(c(1L, 4L), c(2L, 4L)))
})

test_that("the tag around a barcode is read only when it groups the cells", {
  bc <- c("AAACCCAAGAACGTGC", "AAACCCAAGATGCGAC", "AAACCCAAGCCATGCC", "TTTGTCATCGGAGGTA")
  tags <- seqout:::.library_tags
  # GSE182227: the library before the barcode
  expect_equal(tags(c(paste0("OP10_", bc, "-1"), paste0("OP9GEX_", bc, "-1"))), rep(c("OP10", "OP9GEX"), each = 4))
  # a merged Seurat object: the library after it
  expect_equal(tags(c(paste0(bc, "-1_1"), paste0(bc, "-1_2"))), rep(c("1", "2"), each = 4))
  # one library, a bare barcode, or a tag for every cell say nothing
  expect_null(tags(paste0("OP10_", bc, "-1")))
  expect_null(tags(paste0(bc, "-1")))
  expect_null(tags(paste0("c", 1:4, "_", bc, "-1")))
  expect_null(tags(c("cell1", "cell2")))
  expect_null(tags(c(paste0("OP10_", bc[1], "-1"), paste0(bc[2], "-1"), paste0("OP9_", bc[3:4], "-1"))))
})

test_that("a pooled matrix carries the library of each cell (GSE182227)", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  bc <- c("AAACCCAAGAACGTGC", "AAACCCAAGATGCGAC", "AAACCCAAGCCATGCC", "TTTGTCATCGGAGGTA")
  cells <- c(paste0("OP10_", bc, "-1"), paste0("OP12_", bc, "-1"))
  unit <- mtx_unit(write_triplet(dir, cells, stem = "GSE1"), sample = NA_character_, label = "GSE1")
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  expect_equal(m$obs$library, rep(c("OP10", "OP12"), each = 4))
})

test_that("the library tag maps cells to GSMs when it is a sample's title", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  local_mocked_bindings(.sample_rows = function(counts) {
    data.frame(accession = c("GSM1", "GSM2"), title = c("OP10", "OP12"), tissue = c("tumor", "normal"))
  })
  bc <- c("AAACCCAAGAACGTGC", "AAACCCAAGATGCGAC", "AAACCCAAGCCATGCC", "TTTGTCATCGGAGGTA")
  cells <- c(paste0("OP10_", bc, "-1"), paste0("OP12_", bc, "-1"))
  unit <- mtx_unit(write_triplet(dir, cells, stem = "GSE1"), sample = NA_character_, label = "GSE1")
  m <- seqout:::.read_unit(fake_counts(dir), unit)
  out <- seqout:::.attach_sample_metadata(as_matrix(m), fake_counts(dir))$obs
  expect_equal(out$sample, rep(c("GSM1", "GSM2"), each = 4))
  expect_equal(out$tissue, rep(c("tumor", "normal"), each = 4))
})

test_that("SeqoutUnits says how much of each unit is on disk", {
  dir <- withr::local_tempdir()
  unit <- function(i) {
    list(
      label = paste0("GSM", i), fmt = "10x_h5", sample = paste0("GSM", i), platform = NA_character_,
      files = list(list(url = paste0(FTP, "/GSM", i, "_x.h5"), role = "h5", name = paste0("GSM", i, "_x.h5"))),
      metadata_files = list()
    )
  }
  writeLines("whole", file.path(dir, "GSM1_x.h5"))
  writeLines("ha", file.path(dir, "GSM2_x.h5.part"))
  counts <- fake_counts(dir)
  expect_equal(
    vapply(1:3, function(i) seqout:::.cache_state(counts, unit(i)), ""),
    c("cached", "partial", "missing")
  )

  # the directory is listed once, and a path outside it is asked for itself
  elsewhere <- withr::local_tempdir()
  outside <- function(name) {
    u <- unit(4)
    u$files[[1]]$url <- file.path(elsewhere, name)
    u
  }
  writeLines("whole", file.path(elsewhere, "a.h5"))
  writeLines("ha", file.path(elsewhere, "b.h5.aria2c"))
  listed <- 0L
  local_mocked_bindings(.cache_listing = function(counts) {
    listed <<- listed + 1L
    list.files(dir)
  })
  units <- c(lapply(1:3, unit), lapply(c("a.h5", "b.h5", "c.h5"), outside))
  on_disk <- seqout:::.cache_listing(counts)
  expect_equal(
    vapply(units, function(u) seqout:::.cache_state(counts, u, on_disk), ""),
    c("cached", "partial", "missing", "cached", "partial", "missing")
  )
  expect_identical(listed, 1L)
})

test_that("a series-level table keeps the key side of its columns between units", {
  df <- data.frame(
    barcode = c(
      "GSM1_AAACCTGAGATCGATA-1", "GSM1_AAACCTGAGCAGGTCA-1",
      "GSM2_AAACCTGAGATCGATA-1", "GSM2_AAACCTGAGGGTTAGC-1"
    ),
    type = c("T", "B", "NK", "T")
  )
  units <- list(
    GSM1 = c("AAACCTGAGATCGATA-1", "AAACCTGAGCAGGTCA-1"),
    GSM2 = c("AAACCTGAGGGTTAGC-1", "AAACCTGAGATCGATA-1")
  )
  cache <- new.env(parent = emptyenv())
  rows <- lapply(names(units), function(s) {
    kept <- seqout:::.locate_cells(units[[s]], df, s, cache = cache, path = "t.tsv")
    # the same answer as a table matched from scratch
    expect_identical(kept, seqout:::.locate_cells(units[[s]], df, s))
    kept$rows
  })
  expect_identical(rows, list(c(1L, 2L), c(4L, 3L)))

  kc <- cache[["sidecar-keys\rt.tsv\r1"]]
  expect_true(is.environment(kc))
  # the sample prefix named every cell, so no looser spelling was built
  expect_setequal(ls(kc), c("keys", "singles", "exact"))

  # a looser spelling is built once and found again by the next unit
  loose <- seqout:::.key_cache(sub("-1$", "", df$barcode))
  seqout:::.match_cell_ids(units$GSM1, loose$keys, kc = loose)
  built <- loose$no_well
  expect_false(is.null(built))
  loose$no_well[] <- NA
  seqout:::.match_cell_ids(units$GSM2, loose$keys, kc = loose)
  expect_true(all(is.na(loose$no_well)))
})

test_that("grouping attaches SpaceRanger assets and leaves the urls alone", {
  matrix <- "GSM1_square_008um_filtered_feature_bc_matrix.h5"
  assets <- c(
    "GSM1_square_008um_tissue_positions.parquet",
    "GSM1_square_016um_tissue_positions.parquet",
    "GSM1_scalefactors_json.json.gz",
    "GSM1_tissue_lowres_image.png.gz",
    "GSM1_tissue_hires_image.png.gz"
  )
  other <- "GSM2_tissue_positions_list.csv.gz"
  # the names still classify as files to skip
  expect_setequal(file_role(c(assets, other)), "skip")
  files <- do.call(rbind, Map(meta_file, c(matrix, assets, other), c(rep("GSM1", 6), "GSM2")))
  units <- seqout:::.group_units(files, "GSE1")
  expect_length(units, 1L)
  unit <- units[[1]]
  # its own bin only, lowres rather than hires, and no other sample's
  expect_equal(vapply(unit$spatial_files, function(f) f$name, ""), assets[c(1, 3, 4)])
  expect_equal(seqout:::.unit_urls(unit), paste0(FTP, "/", matrix))
  # the table of units keeps its shape, and a prefetch asks for the assets too
  expect_false("spatial_files" %in% names(seqout:::.units_tibble(units)))
  asked <- NULL
  local_mocked_bindings(.counts_download = function(counts, urls, ...) asked <<- urls)
  seqout:::.prefetch_units(NULL, units)
  expect_setequal(asked, paste0(FTP, "/", c(matrix, assets[c(1, 3, 4)])))

  # a series-level asset goes to a unit with no sample, never to a sample's
  series <- do.call(rbind, Map(
    meta_file,
    c("GSE1_matrix.h5", "GSM1_matrix.h5", "GSE1_tissue_positions_list.csv.gz"),
    c(NA, "GSM1", NA)
  ))
  got <- lapply(seqout:::.group_units(series, "GSE1"), function(u) {
    vapply(u$spatial_files, function(f) f$name, "")
  })
  by_sample <- vapply(seqout:::.group_units(series, "GSE1"), function(u) u$sample, "")
  expect_equal(got[[which(is.na(by_sample))]], "GSE1_tissue_positions_list.csv.gz")
  expect_length(got[[which(by_sample %in% "GSM1")]], 0L)
})

test_that("a tar carries its SpaceRanger assets onto the unit inside", {
  skip_if_not_installed("Matrix")
  dir <- withr::local_tempdir()
  members <- c(WU, list(
    "CID1/spatial/tissue_positions_list.csv" =
      "CID1_AAAC,1,0,0,10,20\nCID1_AAAG,1,0,1,30,40\nCID1_AAAT,1,1,0,50,60\n"
  ))
  unit <- tar_unit(make_tar(dir, members))
  outside <- file.path(dir, "GSM1_scalefactors_json.json")
  unit$spatial_files <- list(list(
    url = outside, role = "skip", sample = "GSM1", name = "GSM1_scalefactors_json.json"
  ))
  counts <- fake_counts(dir)
  inner <- seqout:::.expand_tar(counts, unit)
  expect_equal(
    vapply(inner$spatial_files, function(f) f$name, ""),
    c("GSM1_scalefactors_json.json", "CID1/spatial/tissue_positions_list.csv")
  )
  # the tar still carries the rest across
  expect_equal(inner$sample, "GSM1")
  expect_equal(inner$platform, "GPL1")
  expect_equal(unit_metadata(inner), "CID1/metadata.csv")
  writeLines("{}", outside)
  obs <- seqout:::.read_unit(counts, inner)$obs
  expect_equal(obs$pxl_col_in_fullres, c(20L, 40L, 60L))
})
