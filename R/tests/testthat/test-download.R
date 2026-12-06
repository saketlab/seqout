mock_curl <- function(fail_on = character(0), status_404 = character(0),
                      status_503_once = character(0), env = parent.frame()) {
  testthat::local_mocked_bindings(.retry_pause = function(attempt) invisible(), .env = env)
  log <- new.env(parent = emptyenv())
  log$calls <- list()
  fake <- function(urls, destfiles, resume = FALSE, progress = FALSE, ...) {
    log$calls <- c(log$calls, list(urls))
    error <- ifelse(urls %in% fail_on, "refused", NA_character_)
    for (i in seq_along(destfiles)) {
      # A network failure still leaves whatever arrived before it. An HTTP
      # error leaves the server's error page.
      writeLines(if (is.na(error[i])) "x" else "partial", destfiles[i])
    }
    busy <- urls %in% status_503_once & !urls %in% log$served_503
    log$served_503 <- c(log$served_503, urls[busy])
    for (i in which(busy)) writeLines("<html>503</html>", destfiles[i])
    data.frame(
      url = urls, error = error,
      status_code = ifelse(busy, 503L, ifelse(urls %in% status_404, 404L, 200L)),
      stringsAsFactors = FALSE
    )
  }
  testthat::local_mocked_bindings(
    multi_download = fake, .package = "curl", .env = env
  )
  log
}

test_that("an ftp url that fails is retried over https", {
  ftp <- "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM1/suppl/GSM1_matrix.mtx.gz"
  log <- mock_curl(fail_on = ftp)
  dir <- withr::local_tempdir()
  expect_message(
    seqout:::.curl_download(ftp, file.path(dir, "m.mtx.gz")),
    "retrying"
  )
  expect_length(log$calls, 2)
  expect_equal(log$calls[[2]], sub("^ftp://", "https://", ftp))
})

test_that("the https fallback resumes what an earlier run left in .part", {
  ftp <- "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM1/suppl/GSM1_matrix.mtx.gz"
  dir <- withr::local_tempdir()
  dest <- file.path(dir, "m.mtx.gz")
  writeBin(charToRaw("first half, "), paste0(dest, ".part"))
  seen <- list()
  local_mocked_bindings(.retry_pause = function(attempt) invisible())
  local_mocked_bindings(
    multi_download = function(urls, destfiles, resume = FALSE, ...) {
      seen[[length(seen) + 1L]] <<- list(
        url = urls, resume = resume, had = readChar(destfiles, 100L)
      )
      blocked <- startsWith(urls, "ftp://")
      if (!blocked) cat("second half", file = destfiles, append = TRUE)
      data.frame(
        url = urls, error = if (blocked) "refused" else NA_character_, status_code = 200L
      )
    },
    .package = "curl"
  )
  suppressMessages(seqout:::.curl_download(ftp, dest))
  expect_equal(vapply(seen, function(s) s$resume, logical(1)), c(TRUE, TRUE))
  expect_equal(seen[[2]]$had, "first half, ")
  expect_equal(readChar(dest, 100L), "first half, second half")
  expect_false(file.exists(paste0(dest, ".part")))
})

test_that("only the failed ftp urls are retried", {
  urls <- c(
    "ftp://ftp.ncbi.nlm.nih.gov/a.gz",
    "ftp://ftp.ncbi.nlm.nih.gov/b.gz",
    "https://example.org/c.gz"
  )
  log <- mock_curl(fail_on = urls[2])
  dir <- withr::local_tempdir()
  suppressMessages(
    seqout:::.curl_download(urls, file.path(dir, c("a.gz", "b.gz", "c.gz")))
  )
  expect_equal(log$calls[[2]], "https://ftp.ncbi.nlm.nih.gov/b.gz")
})

test_that("a failing https url is asked again, but never rewritten", {
  url <- "https://example.org/a.gz"
  log <- mock_curl(fail_on = url)
  dir <- withr::local_tempdir()
  expect_error(
    suppressMessages(seqout:::.curl_download(url, file.path(dir, "a.gz"))),
    "Download failed"
  )
  # One attempt and two retries, with no scheme to fall back to.
  expect_length(log$calls, 3)
  expect_true(all(vapply(log$calls, identical, logical(1), url)))
})

test_that("nothing is retried when every download works", {
  log <- mock_curl()
  dir <- withr::local_tempdir()
  seqout:::.curl_download("ftp://host/a.gz", file.path(dir, "a.gz"))
  expect_length(log$calls, 1)
})

test_that("a file already on disk is not fetched again", {
  log <- mock_curl()
  dir <- withr::local_tempdir()
  writeLines("cached", file.path(dir, "a.gz"))
  .download_files("https://host/a.gz", dir, quiet = TRUE)
  expect_length(log$calls, 0)
})

test_that("download_files returns one path per url, in order", {
  mock_curl()
  dir <- withr::local_tempdir()
  paths <- .download_files(c("https://host/a.gz", "https://host/b.gz"), dir, quiet = TRUE)
  expect_equal(basename(paths), c("a.gz", "b.gz"))
})

test_that("an empty url list downloads nothing", {
  dir <- withr::local_tempdir()
  expect_equal(.download_files(character(0), dir), character(0))
})

test_that(".dest_paths keeps colliding basenames apart", {
  urls <- c(
    "https://host/GSM1/filtered_feature_bc_matrix/matrix.mtx.gz",
    "https://host/GSM2/filtered_feature_bc_matrix/matrix.mtx.gz",
    "https://host/GSE1_meta.csv.gz"
  )
  paths <- .dest_paths(urls, "d")
  expect_equal(length(unique(paths)), 3L)
  # Unique names remain unchanged.
  expect_equal(paths[3], file.path("d", "GSE1_meta.csv.gz"))
  expect_true(all(grepl("GSM1|GSM2", basename(paths[1:2]))))
})

test_that("download_supplementary refuses a run rather than widening to its study", {
  local_mocked_bindings(
    seqout_get = function(accession, con = NULL) list(project = "SRP123456")
  )
  expect_error(
    download_supplementary("SRR13927092", "d", con = fake_con()),
    "belong to its project"
  )
})

test_that("a partial download keeps its .part name so it is not taken for done", {
  url <- "https://example.org/a.gz"
  mock_curl(fail_on = url)
  dir <- withr::local_tempdir()
  expect_error(suppressMessages(.download_files(url, dir, quiet = TRUE)), "Download failed")
  expect_false(file.exists(file.path(dir, "a.gz")))
  expect_true(file.exists(file.path(dir, "a.gz.part")))
})

test_that("an http error status is a failure, and its body is not kept", {
  url <- "https://example.org/missing.gz"
  mock_curl(status_404 = url)
  dir <- withr::local_tempdir()
  expect_error(.download_files(url, dir, quiet = TRUE), "HTTP 404")
  expect_false(file.exists(file.path(dir, "missing.gz")))
  expect_false(file.exists(file.path(dir, "missing.gz.part")))
})

test_that("a GSA study reaches its files through every linked GEO twin", {
  local_mocked_bindings(
    project_xref = function(accession, con = NULL) {
      tibble::tibble(accession = c("SRP111", "GSE1", "GSE2"))
    }
  )
  expect_equal(
    seqout:::.xrefs_in(fake_con(), "CRA027437", seqout:::.geo_archives),
    c("GSE1", "GSE2")
  )
})

test_that("a study with no GEO twin reaches no files", {
  local_mocked_bindings(
    project_xref = function(accession, con = NULL) tibble::tibble()
  )
  expect_equal(
    seqout:::.xrefs_in(fake_con(), "CRA027437", seqout:::.geo_archives),
    character(0)
  )
})

fake_runs <- function(..., n = 2) {
  cols <- list(...)
  base <- tibble::tibble(run_accession = paste0("SRR", seq_len(n)))
  for (k in names(cols)) base[[k]] <- cols[[k]]
  base
}

mock_runs <- function(runs, env = parent.frame()) {
  got <- new.env(parent = emptyenv())
  testthat::local_mocked_bindings(
    seqout_get = function(accession, con = NULL) list(runs = runs),
    .download_files = function(urls, dest_dir, names = NULL, ...) {
      got$urls <- urls
      got$names <- names
      invisible(names)
    },
    .env = env
  )
  got
}

test_that("auto falls through to the NCBI copy when ENA has no fastq", {
  got <- mock_runs(fake_runs(
    fastq_ftp = c(NA, NA),
    ncbi_sra_lite_url = c("https://h/SRR1.lite.1", "https://h/SRR2.lite.1")
  ))
  warnings <- testthat::capture_warnings(download_runs("SRP1", "d", quiet = TRUE))
  expect_true(any(grepl("first copy each run offers", warnings)))
  expect_equal(got$names, c("SRR1.sra", "SRR2.sra"))
})

test_that("ENA fastq keeps the names downstream tools glob for", {
  got <- mock_runs(fake_runs(
    fastq_ftp = c("ftp://h/SRR1_1.fastq.gz;ftp://h/SRR1_2.fastq.gz", "ftp://h/SRR2_1.fastq.gz")
  ))
  suppressWarnings(download_runs("SRP1", "d", quiet = TRUE))
  expect_equal(got$names, c("SRR1_1.fastq.gz", "SRR1_2.fastq.gz", "SRR2_1.fastq.gz"))
})

test_that("naming a mode silences the mode warning but not the study one", {
  mock_runs(fake_runs(fastq_ftp = c("ftp://h/a.gz", "ftp://h/b.gz")))
  warnings <- testthat::capture_warnings(
    download_runs("SRP1", "d", mode = "fastq", quiet = TRUE)
  )
  expect_false(any(grepl("No `mode` given", warnings)))
  expect_true(any(grepl("is a study", warnings)))
})

test_that("a run accession downloads its own files, with no study warning", {
  mock_runs(fake_runs(fastq_ftp = "ftp://h/a.gz", n = 1))
  warnings <- testthat::capture_warnings(download_runs("SRR1", "d", quiet = TRUE))
  expect_false(any(grepl("is a study", warnings)))
})

test_that("runs with no downloadable copy are counted, not dropped in silence", {
  got <- mock_runs(fake_runs(fastq_ftp = c("ftp://h/a.gz", NA)))
  warnings <- testthat::capture_warnings(download_runs("SRP1", "d", quiet = TRUE))
  expect_true(any(grepl("1 of 2 runs has no downloadable copy", warnings)))
  expect_length(got$urls, 1)
})

test_that("cloud modes are refused before anything is fetched", {
  expect_error(
    download_runs("SRP1", "d", mode = "s3", con = fake_con()),
    "requester-pays"
  )
})

test_that("a study serving no copy at all errors rather than downloading nothing", {
  mock_runs(fake_runs(library_layout = c("PAIRED", "PAIRED")))
  expect_error(download_runs("SRP1", "d", quiet = TRUE), "No run of SRP1 is served")
})

test_that("a body that does not match its checksum is a failure, not a file", {
  url <- "https://example.org/a.gz"
  mock_curl()
  dir <- withr::local_tempdir()
  expect_error(
    .download_files(url, dir, md5 = "0000000000000000000000000000dead", quiet = TRUE),
    "checksum mismatch"
  )
  expect_false(file.exists(file.path(dir, "a.gz")))
  # A corrupt body must not be resumed into on the next call.
  expect_false(file.exists(file.path(dir, "a.gz.part")))
})

test_that("a matching checksum lets the file through", {
  mock_curl()
  dir <- withr::local_tempdir()
  # written as mock_curl writes it, so Windows' CRLF line ending matches too
  ref <- withr::local_tempfile()
  writeLines("x", ref)
  want <- unname(tools::md5sum(ref))
  paths <- .download_files("https://example.org/a.gz", dir, md5 = want, quiet = TRUE)
  expect_true(file.exists(paths))
})

test_that("fastq checksums are paired with fastq urls, and dropped when they do not line up", {
  runs <- tibble::tibble(
    run_accession = c("SRR1", "SRR2"),
    fastq_ftp = c("ftp://h/a_1.gz;ftp://h/a_2.gz", "ftp://h/b_1.gz"),
    fastq_md5 = c("aaa;bbb", "ccc;ddd")
  )
  picked <- seqout:::.pick_run_files(runs, seqout:::.run_auto_order)
  expect_equal(picked$md5[[1]], c("aaa", "bbb"))
  expect_equal(picked$md5[[2]], NA_character_)
})

test_that("the sra mode prefers the anonymous AWS mirror over the NCBI host", {
  runs <- tibble::tibble(
    run_accession = "SRR1",
    ncbi_sra_url = "https://sra-downloadb/lite",
    ncbi_sra_url_aws = "https://sra-pub-run-odp/full",
    ncbi_sra_lite_url = "https://sra-downloadb/lite"
  )
  picked <- seqout:::.pick_run_files(runs, seqout:::.run_auto_order)
  expect_equal(picked$source, "sra")
  expect_equal(picked$urls[[1]], "https://sra-pub-run-odp/full")
})

test_that("ENA's scheme-less paths are fetched over https, not guessed as ftp", {
  log <- mock_curl()
  dir <- withr::local_tempdir()
  .download_files("ftp.sra.ebi.ac.uk/vol1/fastq/SRR1/SRR1_1.fastq.gz", dir, quiet = TRUE)
  expect_equal(log$calls[[1]], "https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR1/SRR1_1.fastq.gz")
  # An explicit scheme is left alone, so the ftp fallback still has work to do.
  expect_equal(seqout:::.with_scheme("ftp://h/a.gz"), "ftp://h/a.gz")
})

mock_bams <- function(bams, env = parent.frame()) {
  got <- new.env(parent = emptyenv())
  testthat::local_mocked_bindings(
    seqout_get = function(accession, con = NULL) list(bams = bams),
    .download_files = function(urls, dest_dir, names = NULL, md5 = NULL, ...) {
      got$urls <- urls
      got$names <- names
      invisible(names)
    },
    .env = env
  )
  got
}

test_that("requester-pays alignments are named, not silently skipped", {
  got <- mock_bams(tibble::tibble(
    run_accession = c("SRR1", "SRR2"),
    filename = c("a.bam", "b.bam"),
    url = c("", ""),
    https_url = c("https://h/a.bam", NA),
    s3_url = c(NA, "s3://sra-pub-src-5/SRR2/b.bam"),
    md5 = c("aaa", "bbb")
  ))
  warnings <- testthat::capture_warnings(download_bams("SRP1", "d", quiet = TRUE))
  expect_true(any(grepl("requester-pays", warnings)))
  expect_true(any(grepl("--request-payer requester", warnings)))
  expect_equal(got$urls, "https://h/a.bam")
})

test_that("a study whose alignments are all requester-pays downloads nothing", {
  mock_bams(tibble::tibble(
    run_accession = "SRR1", filename = "a.bam", url = "", https_url = NA,
    s3_url = "s3://b/a.bam", md5 = "aaa"
  ))
  expect_equal(suppressWarnings(download_bams("SRP1", "d", quiet = TRUE)), character(0))
})

test_that("submitters reusing a filename get it qualified by run", {
  bams <- tibble::tibble(
    run_accession = c("SRR1", "SRR2", "SRR3"),
    filename = c("PG29.bam", "PG29.bam", "other.bam")
  )
  expect_equal(
    seqout:::.bam_names(bams),
    c("SRR1_PG29.bam", "SRR2_PG29.bam", "other.bam")
  )
})

test_that("a study with no alignments says so rather than erroring", {
  mock_bams(tibble::tibble())
  # cli_alert_warning signals a message, not a warning condition.
  expect_message(
    expect_equal(download_bams("SRP1", "d", quiet = TRUE), character(0)),
    "no submitted alignment files"
  )
})

test_that("download_dump builds one URL and one filename per table", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .remote_bytes = function(url) 1e6,
    .download_files = function(urls, dest_dir, names = NULL, md5 = NULL,
                               overwrite = FALSE, quiet = FALSE) {
      seen <<- list(urls = urls, dest_dir = dest_dir, names = names)
      file.path(dest_dir, names)
    }
  )

  download_dump(
    dest_dir = "dump",
    tables = c("geo_series", "unified_metadata"),
    quiet = TRUE, con = fake_con()
  )
  expect_equal(seen$urls, paste0(
    fake_con()$data_url, c("/geo_series.parquet", "/unified_metadata.parquet")
  ))
  expect_equal(seen$names, c("geo_series.parquet", "unified_metadata.parquet"))
  expect_equal(seen$dest_dir, "dump")
})

test_that("download_dump defaults to every table", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .remote_bytes = function(url) 1e6,
    .download_files = function(urls, dest_dir, names = NULL, ...) {
      seen <<- names
      character(0)
    }
  )
  con <- fake_con()
  download_dump(dest_dir = "dump", quiet = TRUE, con = con)
  expect_equal(length(seen), length(con$tables))
})

test_that("download_dump names a table it does not have", {
  expect_error(
    download_dump(dest_dir = "dump", tables = "not_a_table", con = fake_con()),
    "Not a Seqout table"
  )
})

test_that("the size is reported before the transfer, and survives a silent HEAD", {
  testthat::local_mocked_bindings(
    .remote_bytes = function(url) 2.1e9,
    .download_files = function(...) character(0)
  )
  expect_message(
    download_dump(dest_dir = "dump", tables = "geo_series", con = fake_con()),
    "2.1 GB"
  )

  testthat::local_mocked_bindings(
    .remote_bytes = function(url) NA_real_,
    .download_files = function(...) character(0)
  )
  expect_message(
    download_dump(dest_dir = "dump", tables = c("geo_series", "sra_runs"), con = fake_con()),
    "Fetching 2 tables"
  )
})

test_that("download_dump reads the connection's own dump location", {
  seen <- NULL
  testthat::local_mocked_bindings(
    .remote_bytes = function(url) NA_real_,
    .download_files = function(urls, ...) {
      seen <<- urls
      character(0)
    }
  )
  con <- fake_con()
  con$data_url <- "/mnt/mirror"
  download_dump(dest_dir = "dump", tables = "geo_series", quiet = TRUE, con = con)
  expect_equal(seen, "/mnt/mirror/geo_series.parquet")
})

test_that("run_files lists one row per file, with size and checksum per mate", {
  runs <- fake_runs(
    fastq_ftp = c("ftp/SRR1_1.fastq.gz;ftp/SRR1_2.fastq.gz", NA),
    fastq_bytes = c("100;200", NA),
    fastq_md5 = c("m1;m2", NA),
    ncbi_sra_lite_url = c(NA, "https://h/SRR2.lite.1"),
    ncbi_sra_lite_bytes = c(NA, "50")
  )
  out <- run_files(runs)
  expect_equal(out$run, c("SRR1", "SRR1", "SRR2"))
  expect_equal(out$mode, c("fastq", "fastq", "sra_lite"))
  expect_equal(out$name, c("SRR1_1.fastq.gz", "SRR1_2.fastq.gz", "SRR2.sra"))
  expect_equal(out$bytes, c(100, 200, 50))
  expect_equal(out$md5, c("m1", "m2", NA))
})

test_that("run_files with a mode drops runs not served that way; none gives an empty table", {
  runs <- fake_runs(fastq_ftp = c("ftp/SRR1.fastq.gz", NA), fastq_bytes = c("7", NA))
  expect_equal(run_files(runs, mode = "fastq")$run, "SRR1")
  empty <- run_files(runs, mode = "sra")
  expect_equal(nrow(empty), 0)
  expect_named(empty, c("run", "mode", "url", "name", "bytes", "md5"))
})

test_that("run_files takes an accession and matches what download_runs would fetch", {
  runs <- fake_runs(fastq_ftp = c("ftp/a.fastq.gz", "ftp/b.fastq.gz"))
  got <- mock_runs(runs)
  expect_equal(run_files("SRP1", mode = "fastq")$url, c("ftp/a.fastq.gz", "ftp/b.fastq.gz"))
  suppressWarnings(download_runs("SRP1", "d", mode = "fastq", quiet = TRUE))
  expect_equal(got$urls, run_files("SRP1", mode = "fastq")$url)
})

test_that("downloads never pick a directory on their own", {
  for (f in list(download_supplementary, download_runs, download_bams)) {
    expect_error(f("GSE1", con = fake_con()), "dest_dir")
  }
  expect_error(download_dump(con = fake_con()), "dest_dir")
})

test_that("a 503 is retried, not reported as a failure", {
  url <- "https://ftp.ncbi.nlm.nih.gov/geo/samples/GSM1/suppl/GSM1.RCC.gz"
  log <- mock_curl(status_503_once = url)
  dir <- withr::local_tempdir()
  dest <- file.path(dir, "GSM1.RCC.gz")
  suppressMessages(seqout:::.curl_download(url, dest))
  expect_length(log$calls, 2)
  expect_equal(readLines(dest), "x")
})

test_that("only 408, 429 and 5xx count as transient HTTP errors", {
  expect_equal(
    seqout:::.is_transient(c(NA, "refused", "HTTP 404", "HTTP 403", "HTTP 429", "HTTP 503", "HTTP 408")),
    c(FALSE, TRUE, FALSE, FALSE, TRUE, TRUE, TRUE)
  )
})

test_that("the downloader is the best one installed", {
  on_path <- function(tools) {
    local_mocked_bindings(
      .tool_path = function(tool) if (tool %in% tools) paste0("/bin/", tool),
      .env = parent.frame()
    )
  }
  pick <- function(setting) withr::with_envvar(c(SEQOUT_DOWNLOADER = setting), seqout:::.external_downloader())
  on_path(c("aria2c", "axel"))
  expect_equal(pick("auto"), "aria2c")
  expect_equal(pick(""), "aria2c")
  expect_equal(pick("AXEL"), "axel")
  expect_null(pick("builtin"))
  expect_error(pick("wget"), "SEQOUT_DOWNLOADER")
  on_path("axel")
  expect_equal(pick("auto"), "axel")
  expect_warning(expect_null(pick("aria2c")), "not installed")
  on_path(character(0))
  expect_null(pick("auto"))
})

fake_accelerator <- function(tool, fail = character(0), env = parent.frame()) {
  log <- new.env(parent = emptyenv())
  log$runs <- list()
  testthat::local_mocked_bindings(
    .external_downloader = function() tool,
    .run_accelerator = function(tool, urls, scratch, workers, per_file, quiet) {
      log$runs <- c(log$runs, list(list(urls = urls, workers = workers, per_file = per_file)))
      ok <- !urls %in% fail
      for (i in seq_along(urls)) {
        writeLines(if (ok[i]) "whole" else "half", scratch[i])
        # the state file goes when the last segment lands
        state <- paste0(scratch[i], if (tool == "aria2c") ".aria2" else ".st")
        if (ok[i]) unlink(state) else file.create(state)
      }
      ok
    },
    .env = env
  )
  log
}

test_that("an accelerator takes the files and curl takes what it leaves", {
  for (tool in c("aria2c", "axel")) {
    dir <- withr::local_tempdir()
    urls <- paste0("https://h/", c("a", "b"), ".gz")
    fast <- fake_accelerator(tool, fail = urls[2])
    slow <- mock_curl()
    paths <- seqout:::.download_files(urls, dir, quiet = TRUE)
    expect_equal(readLines(paths[1]), "whole")
    expect_equal(readLines(paths[2]), "x")
    expect_equal(unlist(slow$calls), urls[2])
    expect_length(fast$runs, 1)
  }
})

test_that("where ftp is blocked the accelerator is given the https path", {
  dir <- withr::local_tempdir()
  ftp <- "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM1/suppl/GSM1_matrix.mtx.gz"
  fast <- fake_accelerator("aria2c", fail = ftp)
  slow <- mock_curl()
  path <- seqout:::.download_files(ftp, dir, quiet = TRUE)
  expect_equal(readLines(path), "whole")
  expect_equal(vapply(fast$runs, function(r) r$urls, ""), c(ftp, sub("^ftp", "https", ftp)))
  expect_length(slow$calls, 0)
})

test_that("a file the accelerator fetched is still checked against its md5", {
  dir <- withr::local_tempdir()
  fake_accelerator("axel")
  mock_curl()
  expect_error(
    seqout:::.download_files("https://h/a.gz", dir, md5 = strrep("0", 32), quiet = TRUE),
    "checksum mismatch"
  )
  expect_false(file.exists(file.path(dir, "a.gz")))
})

test_that("a segmented leftover without its state file is not resumed", {
  dir <- withr::local_tempdir()
  stale <- file.path(dir, "a.gz.aria2c")
  writeLines("segments, in no order", stale)
  seen <- NULL
  local_mocked_bindings(
    .external_downloader = function() "aria2c",
    .run_accelerator = function(tool, urls, scratch, ...) {
      seen <<- file.exists(stale)
      writeLines("whole", scratch)
      TRUE
    }
  )
  seqout:::.download_files("https://h/a.gz", dir, quiet = TRUE)
  expect_false(seen)
  expect_equal(readLines(file.path(dir, "a.gz")), "whole")
})

test_that("connections are split between the files in flight", {
  dir <- withr::local_tempdir()
  fast <- fake_accelerator("aria2c")
  seqout:::.download_files(paste0("https://h/", letters[1:4], ".gz"), dir, quiet = TRUE)
  expect_equal(fast$runs[[1]][c("workers", "per_file")], list(workers = 4L, per_file = 2L))
})

test_that("axel takes a few files and leaves a long list to curl", {
  urls <- paste0("https://h/", letters[1:9], ".gz")
  few <- urls[seq_len(seqout:::.max_connections)]

  dir <- withr::local_tempdir()
  fast <- fake_accelerator("axel")
  slow <- mock_curl()
  paths <- seqout:::.download_files(urls, dir, quiet = TRUE)
  expect_length(fast$runs, 0)
  expect_setequal(unlist(slow$calls), urls)
  expect_true(all(file.exists(paths)))
  # nothing of axel's is left beside the files
  expect_length(list.files(dir, pattern = "[.](axel|st|part)$"), 0)

  dir <- withr::local_tempdir()
  paths <- seqout:::.download_files(few, dir, quiet = TRUE)
  expect_length(fast$runs, 1)
  expect_equal(fast$runs[[1]]$urls, few)
  expect_equal(unique(vapply(paths, readLines, "")), "whole")

  # aria2c reads a list, so it keeps the long one
  dir <- withr::local_tempdir()
  fast <- fake_accelerator("aria2c")
  seqout:::.download_files(urls, dir, quiet = TRUE)
  expect_length(fast$runs, 1)
})

test_that("the build is picked for the machine", {
  target <- function(sysname, machine) seqout:::.aria2_target(c(sysname = sysname, machine = machine))
  expect_equal(target("Linux", "x86_64"), "linux-x86_64")
  expect_equal(target("Linux", "aarch64"), "linux-aarch64")
  expect_equal(target("Darwin", "arm64"), "macos-arm64")
  expect_equal(target("Darwin", "x86_64"), "macos-x86_64")
  expect_equal(target("Windows", "x86-64"), "windows-x86_64")
  expect_equal(target("Windows", "x86"), "windows-x86")
  expect_null(target("Windows", "arm64"))
  expect_null(target("Linux", "riscv64"))
  expect_equal(seqout:::.aria2_binary("Windows"), "aria2c.exe")
  expect_equal(seqout:::.aria2_binary("Linux"), "aria2c")
  # the same table as python/src/seqout/aria2.py
  expect_match(seqout:::.aria2_builds[["windows-x86_64"]][["sha256"]], "^67d01530")
  expect_match(seqout:::.aria2_builds[["windows-x86"]][["url"]], "aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-32bit-build1.zip", fixed = TRUE)
})

test_that("install_aria2c unpacks a verified build, which is then the downloader", {
  # a Unix build: Windows looks for aria2c.exe, tested below
  skip_on_os("windows")
  skip_if_not(exists("sha256sum", envir = asNamespace("tools")), "needs tools::sha256sum")
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = home, XDG_DATA_HOME = file.path(home, "xdg"))
  src <- withr::local_tempdir()
  dir.create(file.path(src, "aria2c-linux-x86_64"))
  writeLines(c("#!/bin/sh", "echo aria2"), file.path(src, "aria2c-linux-x86_64", "aria2c"))
  archive <- file.path(src, "a.tar.gz")
  withr::with_dir(src, utils::tar(archive, "aria2c-linux-x86_64", compression = "gzip"))
  asked <- character(0)
  local_mocked_bindings(
    .aria2_target = function(...) "linux-x86_64",
    .fetch_release = function(url, path, ...) {
      asked <<- c(asked, url)
      file.copy(archive, path)
    }
  )

  # an archive that is not the pinned one is refused and leaves nothing
  expect_error(install_aria2c(), "not the pinned one")
  expect_null(seqout:::.aria2c_path())

  build <- seqout:::.aria2_builds
  build[["linux-x86_64"]][["sha256"]] <- unname(tools::sha256sum(archive))
  local_mocked_bindings(.aria2_builds = build)
  path <- suppressMessages(install_aria2c())
  expect_equal(path, seqout:::.aria2c_path())
  expect_match(asked[1], "saketkc/aria2/releases/download/static-1.37.0-1/aria2c-linux-x86_64.tar.gz", fixed = TRUE)
  # a second call downloads nothing, but force does
  suppressMessages(install_aria2c())
  expect_length(asked, 2)
  suppressMessages(install_aria2c(force = TRUE))
  expect_length(asked, 3)

  local_mocked_bindings(Sys.which = function(names) setNames(rep("", length(names)), names), .package = "base")
  expect_equal(seqout:::.tool_path("aria2c"), path)
  expect_null(seqout:::.tool_path("axel"))
  expect_equal(withr::with_envvar(c(SEQOUT_DOWNLOADER = "auto"), seqout:::.external_downloader()), "aria2c")
})

test_that("an aria2c the Python client installed is found too", {
  # the execute bit decides; Windows has none
  skip_on_os("windows")
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = file.path(home, "r"), XDG_DATA_HOME = home)
  dir <- file.path(home, "seqout", "tools", "static-1.37.0-1")
  dir.create(dir, recursive = TRUE)
  writeLines("#!/bin/sh", file.path(dir, "aria2c"))
  expect_null(seqout:::.aria2c_path())
  Sys.chmod(file.path(dir, "aria2c"), "0755")
  expect_equal(seqout:::.aria2c_path(), file.path(dir, "aria2c"))
})

test_that("a Windows zip unpacks to aria2c.exe", {
  skip_if_not(exists("sha256sum", envir = asNamespace("tools")), "needs tools::sha256sum")
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = home, XDG_DATA_HOME = file.path(home, "xdg"))
  src <- withr::local_tempdir()
  dir.create(file.path(src, "aria2-1.37.0-win-64bit-build1"))
  writeLines("MZ fake", file.path(src, "aria2-1.37.0-win-64bit-build1", "aria2c.exe"))
  archive <- file.path(src, "a.zip")
  withr::with_dir(src, utils::zip(archive, "aria2-1.37.0-win-64bit-build1", flags = "-rq"))
  skip_if_not(file.exists(archive), "no zip program")
  build <- seqout:::.aria2_builds
  build[["windows-x86_64"]][["sha256"]] <- unname(tools::sha256sum(archive))
  local_mocked_bindings(
    .aria2_builds = build, .aria2_target = function(...) "windows-x86_64",
    .aria2c_path = function() NULL,
    .fetch_release = function(url, path, ...) file.copy(archive, path)
  )
  path <- suppressMessages(install_aria2c())
  expect_equal(basename(path), "aria2c.exe")
  expect_equal(readLines(path), "MZ fake")
})

test_that("aria2c is installed on first use unless the user turned it off", {
  # the failure marker is looked for beside the tools directory
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = home, XDG_DATA_HOME = file.path(home, "xdg"))
  calls <- 0L
  local_mocked_bindings(
    .tool_path = function(tool) NULL,
    install_aria2c = function(...) calls <<- calls + 1L
  )
  pick <- function(install) {
    assign("aria2c_offered", FALSE, envir = seqout:::.seqout_state)
    withr::with_envvar(
      c(SEQOUT_DOWNLOADER = "auto", SEQOUT_INSTALL_ARIA2C = install),
      seqout:::.external_downloader()
    )
  }
  expect_null(pick("false"))
  expect_equal(calls, 0L)
  expect_null(suppressMessages(pick("")))
  expect_equal(calls, 1L)
})

test_that("a failed automatic install is not tried again for a day", {
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = home, XDG_DATA_HOME = file.path(home, "xdg"))
  calls <- 0L
  local_mocked_bindings(
    .tool_path = function(tool) NULL,
    install_aria2c = function(...) {
      calls <<- calls + 1L
      stop("no route to host")
    }
  )
  first_download <- function() {
    assign("aria2c_offered", FALSE, envir = seqout:::.seqout_state)
    withr::with_envvar(
      c(SEQOUT_DOWNLOADER = "auto", SEQOUT_INSTALL_ARIA2C = "true"),
      seqout:::.external_downloader()
    )
  }
  expect_warning(expect_null(first_download()), "not installed: no route to host")
  # named and placed as the Python client's marker is
  marker <- paste0(seqout:::.aria2_dir(), ".failed")
  expect_identical(basename(marker), paste0(seqout:::.aria2_release, ".failed"))
  expect_true(file.exists(marker))
  expect_no_warning(expect_null(first_download()))
  expect_equal(calls, 1L)

  # past a day the install is tried again
  Sys.setFileTime(marker, Sys.time() - seqout:::.aria2_retry_after - 60)
  expect_warning(first_download(), "not installed")
  expect_equal(calls, 2L)

  # the Python client's marker holds the R client off too
  unlink(marker)
  theirs <- file.path(home, "xdg", "seqout", "tools", paste0(seqout:::.aria2_release, ".failed"))
  dir.create(dirname(theirs), recursive = TRUE)
  file.create(theirs)
  expect_no_warning(first_download())
  expect_equal(calls, 2L)
})

test_that("an explicit install_aria2c ignores the failure marker", {
  skip_if_not(exists("sha256sum", envir = asNamespace("tools")), "needs tools::sha256sum")
  home <- withr::local_tempdir()
  withr::local_envvar(R_USER_DATA_DIR = home, XDG_DATA_HOME = file.path(home, "xdg"))
  seqout:::.note_aria2_failure()
  expect_true(seqout:::.aria2_failed_recently())
  asked <- 0L
  local_mocked_bindings(
    .aria2_target = function(...) "linux-x86_64",
    .fetch_release = function(url, path, ...) {
      asked <<- asked + 1L
      writeLines("not the build", path)
    }
  )
  # it got as far as the checksum, so the marker did not stop it
  expect_error(install_aria2c(), "not the pinned one")
  expect_equal(asked, 1L)
})

test_that("a release fetch is retried as a download is", {
  tries <- 0L
  pauses <- integer(0)
  local_mocked_bindings(.retry_pause = function(attempt) pauses <<- c(pauses, attempt))
  fetch <- function(messages) {
    tries <<- 0L
    pauses <<- integer(0)
    local_mocked_bindings(
      curl_download = function(url, destfile, ...) {
        tries <<- tries + 1L
        if (tries <= length(messages)) stop(messages[tries])
        destfile
      },
      .package = "curl"
    )
    seqout:::.fetch_release("https://h/a.tar.gz", tempfile())
  }
  fetch(c("TLS connect error", "HTTP error 503."))
  expect_equal(tries, 3L)
  expect_equal(pauses, 1:2)
  # a missing release will not appear on a second request
  expect_error(fetch("HTTP error 404."), "404")
  expect_equal(tries, 1L)
  expect_length(pauses, 0)
  expect_error(fetch(rep("Timeout was reached", 3)), "Timeout")
  expect_equal(tries, 3L)
})

test_that("progress on seqout_counts and per-call overrides control quiet flag", {
  dir <- withr::local_tempdir()
  seen_quiet <- logical(0)
  local_mocked_bindings(
    .download_files = function(urls, dest_dir, quiet = FALSE, ...) {
      seen_quiet <<- c(seen_quiet, quiet)
      for (u in urls) writeLines("x", file.path(dest_dir, basename(u)))
    }
  )
  counts <- mock_counts("GSE1")
  h <- attr(counts, ".counts_handle")
  h$cache_dir <- dir
  h$cache <- new.env(parent = emptyenv())
  h$progress <- TRUE
  attr(counts, ".counts_handle") <- h
  unit <- list(files = list(list(url = "https://h/a.tsv")), metadata_files = list())

  seqout:::.fetch_unit(counts, unit)
  seqout:::.fetch_unit(seqout:::.with_progress(counts, FALSE), unit)
  h$progress <- FALSE
  attr(counts, ".counts_handle") <- h
  seqout:::.fetch_unit(counts, unit)
  seqout:::.fetch_unit(seqout:::.with_progress(counts, TRUE), unit)

  expect_equal(seen_quiet, c(FALSE, TRUE, TRUE, FALSE))
  # the override is a copy: the table and its shared cache keep no trace of it
  expect_false(attr(counts, ".counts_handle")$progress)
  expect_length(ls(h$cache, all.names = TRUE), 0L)
})
