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
  expect_message(seqout_fragments(counts), "indexTabix")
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
    .download_files = function(urls, dest_dir, ...) asked <<- urls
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
  local_mocked_bindings(
    .counts_files = function(x) files,
    .download_files = function(urls, dest_dir, ...) invisible(NULL)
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
