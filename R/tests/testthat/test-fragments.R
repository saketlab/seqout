test_that("fragments file names are recognised across submitter spellings", {
  expect_true(all(seqout:::.is_fragments(c(
    "GSM1_fragments.tsv.gz",
    "GSM1_atac_fragments.tsv.gz",
    "X061_perm-cells_ds125M_filtered-fragments.tsv.gz",
    "GSM4156590_GM12878.rep1.atac.fragments.bed.gz",
    "GSM1_fragments.tsv"
  ))))
})

test_that("the index, the metrics and the matrix are not fragments", {
  expect_false(any(seqout:::.is_fragments(c(
    "GSM1_fragments.tsv.gz.tbi",
    "GSM1_per_barcode_metrics.csv.gz",
    "GSM1_matrix.mtx.gz",
    "GSM1_barcodes.tsv.gz",
    "fragments_summary.pdf"
  ))))
})

test_that("an ATAC study lists a fragments file per sample", {
  skip_unless_live()

  counts <- counts_of("GSE156478")
  frags <- suppressMessages(seqout_fragments(counts))

  expect_s3_class(frags, "tbl_df")
  expect_true(all(c("sample", "file", "url", "indexed", "path") %in% names(frags)))
  expect_gte(nrow(frags), 17L)
  expect_true(all(grepl("fragments", frags$file)))
  expect_true(all(startsWith(frags$sample, "GSM")))
  # nothing is fetched until asked for
  expect_true(all(is.na(frags$path)))
})

test_that("fragments narrow to the samples asked for", {
  skip_unless_live()

  counts <- counts_of("GSE156478")
  frags <- suppressMessages(seqout_fragments(counts, sample = "GSM5065524"))

  expect_equal(nrow(frags), 1L)
  expect_equal(frags$sample, "GSM5065524")
  expect_match(frags$file, "^GSM5065524_.*fragments[.]tsv[.]gz$")
})

test_that("GEO deposits no tabix index, and the caller is told", {
  skip_unless_live()

  counts <- counts_of("GSE156478")
  expect_message(seqout_fragments(counts), "builds one")
  expect_false(any(suppressMessages(seqout_fragments(counts))$indexed))
})

test_that("a study with no ATAC warns rather than returning nothing quietly", {
  skip_unless_live()

  counts <- counts_of("GSE297547")
  expect_warning(frags <- seqout_fragments(counts), "no fragments file")
  expect_equal(nrow(frags), 0L)
})

test_that("a multiome study ships fragments beside its peak matrix", {
  skip_unless_live()

  counts <- counts_of("GSE200046")
  frags <- suppressMessages(seqout_fragments(counts))

  expect_gte(nrow(frags), 4L)
})

test_that("a deposited index is downloaded beside its fragments file", {
  ftp <- "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/x"
  files <- tibble::tibble(
    name = c("GSM1_fragments.tsv.gz", "GSM2_atac_fragments.tsv.gz", "GSM2_atac_fragments.tsv.gz.tbi"),
    sample = c("GSM1", "GSM2", "GSM2")
  )
  files$url <- file.path(ftp, files$name)
  asked <- NULL
  local_mocked_bindings(
    .counts_files = function(x) files,
    .download_files = function(urls, dest_dir, ...) asked <<- urls,
    .counts_units = function(x, preferred_only = TRUE) list()
  )

  frags <- seqout_fragments(mock_counts(), download = TRUE)

  expect_equal(frags$indexed, c(FALSE, TRUE))
  expect_equal(basename(asked), c(files$name[1:2], files$name[3]))
  expect_equal(basename(frags$path), files$name[1:2])
})

test_that("fragments needs a counts table, not an accession", {
  expect_error(seqout_fragments("GSE156478"), "seqout_counts")
})

test_that("a gzipped tabix index (.tbi.gz) marks indexed TRUE and unzips beside fragments", {
  dir <- withr::local_tempdir()
  frag_p <- file.path(dir, "GSM1_atac_fragments.tsv.gz")
  tbi_gz <- file.path(dir, "GSM1_atac_fragments.tsv.gz.tbi.gz")
  con_f <- gzfile(frag_p, "wt")
  writeLines("chr1\t100\t200\tAAAC-1\t1", con_f)
  close(con_f)
  con_i <- gzfile(tbi_gz, "wb")
  writeBin(charToRaw("TBI_MOCK"), con_i)
  close(con_i)

  ftp <- "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/x"
  files <- tibble::tibble(
    name = c(basename(frag_p), basename(tbi_gz)),
    sample = c("GSM1", "GSM1"),
    url = file.path(ftp, c(basename(frag_p), basename(tbi_gz)))
  )
  counts <- mock_counts()
  attr(counts, ".counts_handle")$cache_dir <- dir
  attr(counts, ".counts_handle")$cache <- new.env()
  local_mocked_bindings(
    .counts_files = function(x) files,
    .download_files = function(urls, dest_dir, ...) invisible(NULL),
    .counts_units = function(x, preferred_only = TRUE) list()
  )

  frags_meta <- seqout_fragments(counts, download = FALSE)
  expect_equal(frags_meta$indexed, TRUE)

  frags_dl <- seqout_fragments(counts, download = TRUE)
  expect_equal(frags_dl$path, frag_p)
  tbi_plain <- file.path(dir, "GSM1_atac_fragments.tsv.gz.tbi")
  expect_true(file.exists(tbi_plain))
  expect_equal(rawToChar(readBin(tbi_plain, "raw", 8L)), "TBI_MOCK")
})

test_that("real GEO series GSE279314 with .tbi.gz reports indexed fragments", {
  skip_unless_live()

  counts <- live(seqout_counts("GSE279314", assay = NULL))
  frags <- seqout_fragments(counts)
  expect_equal(nrow(frags), 1L)
  expect_true(frags$indexed[[1]])
})

test_that("a plain-gzip fragments file sorted by barcode is sorted, bgzipped and indexed", {
  skip_if_not_installed("Rsamtools")
  dir <- withr::local_tempdir()
  path <- file.path(dir, "x_fragments.bed.gz")
  con <- gzfile(path, "w")
  writeLines(c(
    "chr2\t500\t600\tAAAC\t1",
    "chr1\t300\t400\tAAAC\t2",
    "chr1\t100\t200\tCCCG\t1",
    "chr10\t50\t90\tCCCG\t1"
  ), con)
  close(con)

  out <- seqout:::.index_fragments(path)
  expect_equal(out, file.path(dir, "x_fragments.bed.sorted.gz"))
  expect_true(file.exists(paste0(out, ".tbi")))
  hits <- Rsamtools::scanTabix(out, param = GenomicRanges::GRanges("chr1:1-1000"))[[1]]
  expect_equal(hits, c("chr1\t100\t200\tCCCG\t1", "chr1\t300\t400\tAAAC\t2"))
  # a second call reuses the index
  expect_equal(seqout:::.index_fragments(path), out)
})

test_that("a sorted bgzip fragments file is indexed in place", {
  skip_if_not_installed("Rsamtools")
  dir <- withr::local_tempdir()
  plain <- file.path(dir, "y_fragments.tsv")
  writeLines(c("chr1\t100\t200\tCCCG\t1", "chr1\t300\t400\tAAAC\t2"), plain)
  path <- Rsamtools::bgzip(plain, dest = paste0(plain, ".gz"))
  expect_equal(seqout:::.index_fragments(path), path)
  expect_true(file.exists(paste0(path, ".tbi")))
})

write_gz <- function(path, lines) {
  con <- gzfile(path, "w")
  writeLines(lines, con)
  close(con)
  path
}

unsorted_frags <- c(
  "chr2\t500\t600\tAAAC\t1",
  "chr1\t1000\t1100\tAAAC\t2",
  "chr1\t200\t300\tCCCG\t1"
)

# a study whose one fragments file is already in the cache, unindexed
local_frags_study <- function(dir, env = parent.frame()) {
  path <- write_gz(file.path(dir, "GSM1_fragments.tsv.gz"), unsorted_frags)
  counts <- mock_counts()
  attr(counts, ".counts_handle")$cache_dir <- dir
  attr(counts, ".counts_handle")$cache <- new.env()
  local_mocked_bindings(
    .counts_files = function(x) {
      tibble::tibble(name = basename(path), sample = "GSM1", url = paste0("ftp://h/", basename(path)))
    },
    .download_files = function(urls, dest_dir, ...) invisible(NULL),
    .counts_units = function(x, preferred_only = TRUE) list(),
    .env = env
  )
  counts
}

test_that("download = TRUE indexes a fragments file that has no deposited index", {
  skip_if_not_installed("Rsamtools")
  dir <- withr::local_tempdir()
  counts <- local_frags_study(dir)

  frags <- suppressMessages(seqout_fragments(counts, download = TRUE))

  expect_true(frags$indexed)
  expect_equal(basename(frags$path), "GSM1_fragments.tsv.sorted.gz")
  expect_true(file.exists(paste0(frags$path, ".tbi")))
  expect_false(file.exists(file.path(dir, "GSM1_fragments.tsv.sorted.gz.tmp")))
})

test_that("index = FALSE downloads without indexing", {
  dir <- withr::local_tempdir()
  counts <- local_frags_study(dir)

  frags <- suppressMessages(seqout_fragments(counts, download = TRUE, index = FALSE))

  expect_false(frags$indexed)
  expect_equal(frags$path, file.path(dir, "GSM1_fragments.tsv.gz"))
  expect_length(list.files(dir, "[.]tbi$"), 0L)
})

test_that("without Rsamtools the files download and the caller is warned", {
  dir <- withr::local_tempdir()
  counts <- local_frags_study(dir)
  local_mocked_bindings(.has_rsamtools = function() FALSE)

  expect_warning(
    frags <- suppressMessages(seqout_fragments(counts, download = TRUE)),
    "Rsamtools"
  )
  expect_false(frags$indexed)
  expect_equal(basename(frags$path), "GSM1_fragments.tsv.gz")
})

test_that("indexing skips files that are indexed or not on disk", {
  out <- tibble::tibble(
    sample = c("GSM1", "GSM2"), indexed = c(TRUE, FALSE),
    path = c("/no/such/a.tsv.gz", "/no/such/b.tsv.gz")
  )
  local_mocked_bindings(.index_fragments = function(path) stop("must not be called"))
  expect_equal(seqout:::.index_fragments_tibble(out), out)
})

test_that("the in-memory sort orders by chromosome, then numeric start, and drops comments", {
  dir <- withr::local_tempdir()
  src <- write_gz(file.path(dir, "x.tsv.gz"), c("# header", unsorted_frags))
  dest <- file.path(dir, "x.tsv")

  seqout:::.sort_fragments_in_r(src, dest)

  expect_equal(readLines(dest), c(
    "chr1\t200\t300\tCCCG\t1", "chr1\t1000\t1100\tAAAC\t2", "chr2\t500\t600\tAAAC\t1"
  ))
})

test_that("the sort on disk orders by numeric start too", {
  skip_on_os("windows")
  dir <- withr::local_tempdir()
  src <- write_gz(file.path(dir, "x.tsv.gz"), unsorted_frags)
  dest <- file.path(dir, "x.tsv")

  seqout:::.sort_fragments(src, dest)

  expect_equal(readLines(dest)[1:2], c("chr1\t200\t300\tCCCG\t1", "chr1\t1000\t1100\tAAAC\t2"))
})

test_that("a truncated fragments file stops the sort", {
  skip_on_os("windows")
  dir <- withr::local_tempdir()
  full <- write_gz(file.path(dir, "full.tsv.gz"), rep(unsorted_frags, 2000))
  bytes <- readBin(full, "raw", file.size(full))
  cut <- file.path(dir, "cut.tsv.gz")
  writeBin(bytes[seq_len(length(bytes) %/% 2)], cut)

  expect_error(suppressWarnings(seqout:::.sort_fragments(cut, file.path(dir, "x.tsv"))), "gzip")
})

test_that("a CellRanger header does not stop the index", {
  skip_if_not_installed("Rsamtools")
  dir <- withr::local_tempdir()
  path <- write_gz(file.path(dir, "h_fragments.tsv.gz"), c("# id=GSM1", unsorted_frags))

  out <- seqout:::.index_fragments(path)

  hits <- Rsamtools::scanTabix(out, param = GenomicRanges::GRanges("chr1:1-5000"))[[1]]
  expect_equal(hits, c("chr1\t200\t300\tCCCG\t1", "chr1\t1000\t1100\tAAAC\t2"))
})

# fragments with two cells and one background barcode, and a series table
# naming the cells as "<library>+<barcode>", as GSE184462 does
local_annotated_frags <- function(dir, meta = TRUE, env = parent.frame()) {
  write_gz(file.path(dir, "GSE1_metadata.tsv.gz"), c(
    "cellID\tcell type",
    "muscle_1+ACGTACGTACGTAA\tmyocyte",
    "muscle_1+GGGGAAAACCCCTT\tfibroblast",
    "heart_1+CCCCAAAAGGGGTT\tcardiomyocyte"
  ))
  counts <- local_frags_study(dir, env = env)
  write_gz(file.path(dir, "GSM1_fragments.tsv.gz"), c(
    "chr1\t100\t200\tACGTACGTACGTAA\t1",
    "chr1\t300\t400\tTTTTGGGGCCCCAA\t1",
    "chr2\t100\t200\tACGTACGTACGTAA\t1",
    "chr2\t500\t600\tGGGGAAAACCCCTT\t1"
  ))
  files <- if (meta) list(list(name = "GSE1_metadata.tsv.gz", url = "ftp://h/GSE1_metadata.tsv.gz"))
  local_mocked_bindings(
    .counts_units = function(x, preferred_only = TRUE) {
      list(list(label = "GSE1_RAW.tar", sample = NULL, metadata_files = files))
    },
    .env = env
  )
  counts
}

test_that("a download annotates the cells the study's table names", {
  dir <- withr::local_tempdir()
  counts <- local_annotated_frags(dir)

  frags <- suppressMessages(seqout_fragments(counts, download = TRUE, index = FALSE))
  cells <- frags$cells[[1]]

  expect_equal(rownames(cells), c("ACGTACGTACGTAA", "GGGGAAAACCCCTT"))
  expect_equal(cells$`cell type`, c("myocyte", "fibroblast"))
})

test_that("a study with no per-cell table gives NULL cells", {
  dir <- withr::local_tempdir()
  counts <- local_annotated_frags(dir, meta = FALSE)

  frags <- suppressMessages(seqout_fragments(counts, download = TRUE, index = FALSE))

  expect_null(frags$cells[[1]])
})

test_that("a listing without a download has no cells column", {
  dir <- withr::local_tempdir()
  counts <- local_annotated_frags(dir)

  frags <- suppressMessages(seqout_fragments(counts))

  expect_false("cells" %in% names(frags))
})

test_that("fragment barcodes are distinct, in file order, past a header", {
  path <- write_gz(withr::local_tempfile(fileext = ".tsv.gz"), c(
    "# id=CellRanger",
    "chr1\t1\t2\tBBB\t1",
    "chr1\t3\t4\tAAA\t1",
    "chr2\t1\t2\tBBB\t1"
  ))
  expect_equal(seqout:::.fragment_barcodes(path), c("BBB", "AAA"))
})

test_that("an uncompressed fragments file is read and sorted too", {
  dir <- withr::local_tempdir()
  src <- file.path(dir, "x_fragments.tsv")
  writeLines(c("# id=CellRanger", unsorted_frags), src)

  expect_setequal(seqout:::.fragment_barcodes(src), c("AAAC", "CCCG"))
  dest <- file.path(dir, "sorted.tsv")
  seqout:::.sort_fragments(src, dest)
  expect_equal(readLines(dest)[1:2], c("chr1\t200\t300\tCCCG\t1", "chr1\t1000\t1100\tAAAC\t2"))
})
