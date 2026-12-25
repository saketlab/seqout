#' Fetch a list of URLs into a directory
#'
#' Existing files are skipped. curl fetches missing files in parallel.
#'
#' @param urls Character vector of URLs.
#' @param dest_dir Directory to write into. Created when missing.
#' @param overwrite Re-download files that are already present.
#' @param quiet Suppress progress messages.
#'
#' @return The paths of the files in `dest_dir`, invisibly.
#' @noRd
.download_files <- function(urls, dest_dir, names = NULL, md5 = NULL,
                            overwrite = FALSE, quiet = FALSE) {
  rlang::check_required(urls)
  rlang::check_required(dest_dir)
  keep <- !is.na(urls) & nzchar(urls) & !duplicated(urls)
  urls <- urls[keep]
  names <- names[keep]
  md5 <- md5[keep]
  if (length(urls) == 0) {
    return(invisible(character(0)))
  }
  dir.create(dest_dir, recursive = TRUE, showWarnings = FALSE)

  paths <- if (is.null(names)) .dest_paths(urls, dest_dir) else file.path(dest_dir, names)
  missing <- if (overwrite) rep(TRUE, length(urls)) else !file.exists(paths)
  if (overwrite) {
    # or the download resumes from the bytes of the old copy
    unlink(.partial_paths(paths))
  }

  if (any(missing)) {
    if (!quiet) {
      cli::cli_alert_info("Downloading {sum(missing)} file{?s} to {.path {dest_dir}}")
    }
    .curl_download(urls[missing], paths[missing], md5 = md5[missing], quiet = quiet)
  }
  invisible(paths)
}

#' Every partial or state file a downloader can leave beside `paths`
#' @noRd
.partial_paths <- function(paths) {
  if (length(paths) == 0L) {
    return(character(0))
  }
  scratch <- paste0(".", .accelerators)
  suffixes <- c(".part", rbind(scratch, paste0(scratch, .state_suffix)))
  paste0(rep(paths, each = length(suffixes)), suffixes)
}

#' Map urls to destination paths and keep the names distinct
#'
#' Duplicate basenames take parent path segments, to prevent false cache hits.
#' @noRd
.dest_paths <- function(urls, dest_dir) {
  parts <- strsplit(sub("^[a-z]+://", "", urls), "/", fixed = TRUE)
  out <- vapply(parts, function(p) p[length(p)], character(1))
  depth <- 1L
  while (depth < max(lengths(parts))) {
    dup <- duplicated(out) | duplicated(out, fromLast = TRUE)
    if (!any(dup)) {
      break
    }
    depth <- depth + 1L
    out[dup] <- vapply(parts[dup], function(p) {
      paste(utils::tail(p, depth), collapse = "_")
    }, character(1))
  }
  file.path(dest_dir, out)
}

#' Fetch URLs to paths and retry ftp:// over HTTPS
#'
#' NCBI serves the same paths over both schemes. Blocked FTP can still succeed.
#' @noRd
.curl_download <- function(urls, paths, md5 = NULL, quiet = FALSE) {
  urls <- .with_scheme(urls)
  parts <- paste0(paths, ".part")
  # curl takes what an accelerator leaves
  fast <- .accelerate(urls, paths, parts, quiet = quiet)
  reason <- rep(NA_character_, length(urls))
  if (any(!fast)) {
    reason[!fast] <- .fetch_batched(urls[!fast], parts[!fast], resume = TRUE, quiet = quiet)
  }

  retry <- !is.na(reason) & startsWith(urls, "ftp://")
  if (any(retry)) {
    if (!quiet) {
      cli::cli_alert_info("FTP unavailable, retrying {sum(retry)} file{?s} over HTTPS")
    }
    # both schemes serve the same bytes, so the .part is resumed
    urls[retry] <- sub("^ftp://", "https://", urls[retry])
    reason[retry] <- .fetch_batched(urls[retry], parts[retry], resume = TRUE, quiet = quiet)
  }

  for (attempt in seq_len(2)) {
    again <- which(.is_transient(reason))
    if (length(again) == 0) {
      break
    }
    if (!quiet) {
      cli::cli_alert_info("Retrying {length(again)} file{?s} the archive did not serve")
    }
    # a resume appends to the error page left in .part
    unlink(parts[again][startsWith(reason[again], "HTTP ")])
    .retry_pause(attempt)
    reason[again] <- .fetch_batched(urls[again], parts[again], resume = TRUE, quiet = quiet)
  }

  # Rename completed downloads to prevent partial-file cache hits.
  ok <- is.na(reason)
  # a truncated body can still return 200
  reason[ok] <- .body_faults(parts[ok], paths[ok], md5[ok])
  corrupt <- ok & !is.na(reason)
  bad <- which(corrupt & reason != "checksum mismatch")
  if (length(bad) > 0L) {
    if (!quiet) {
      cli::cli_alert_warning(
        "Integrity check failed for {length(bad)} downloaded file{?s}; removing partial{?s} and retrying."
      )
    }
    # never resume into a corrupt stream
    unlink(c(parts[bad], .partial_paths(paths[bad])))
    .retry_pause(1L)
    reason[bad] <- .fetch_batched(
      sub("^ftp://", "https://", urls[bad]), parts[bad],
      resume = FALSE, quiet = quiet
    )
    got <- bad[is.na(reason[bad])]
    reason[got] <- .body_faults(parts[got], paths[got], md5[got])
    corrupt[bad] <- bad %in% got & !is.na(reason[bad])
  }
  ok <- is.na(reason)
  moved <- suppressWarnings(file.rename(parts[ok], paths[ok]))
  reason[which(ok)[!moved]] <- "could not be moved into place"
  ok <- is.na(reason)
  for (p in paths[ok]) .mark_intact(p)
  # never resume into an error page or a corrupt body
  unlink(parts[!ok & (corrupt | startsWith(reason, "HTTP "))])

  if (any(!ok)) {
    cli::cli_abort(c(
      "Download failed for {sum(!ok)} of {length(urls)} file{?s}.",
      "x" = "{basename(paths[!ok])[1]}: {reason[!ok][1]}",
      "i" = if (any(ok)) {
        "{sum(ok)} file{?s} finished; running again retries only the rest."
      } else {
        "Running again resumes where this stopped."
      }
    ))
  }
  invisible(paths)
}

#' Why each downloaded body cannot be trusted, `NA` when it can
#'
#' The published checksum decides first.
#' @noRd
.body_faults <- function(parts, paths, md5 = NULL) {
  faults <- rep(NA_character_, length(parts))
  if (length(md5) > 0L) {
    got <- unname(tools::md5sum(parts))
    faults[which(nzchar(md5) & got != tolower(md5))] <- "checksum mismatch"
  }
  for (i in which(is.na(faults))) {
    faults[i] <- .check_file_integrity(parts[i], paths[i])
  }
  faults
}

#' Files found intact this session: path -> c(size, mtime)
#' @noRd
.integrity_ok_cache <- new.env(parent = emptyenv())

.integrity_id <- function(path, final_path = path) {
  info <- file.info(path)
  list(
    key = paste0(normalizePath(path, winslash = "/", mustWork = FALSE), "\r", final_path),
    stamp = c(info$size, as.numeric(info$mtime))
  )
}

#' Record a file as intact for this session
#' @noRd
.mark_intact <- function(path, final_path = path) {
  id <- .integrity_id(path, final_path)
  assign(id$key, id$stamp, envir = .integrity_ok_cache)
}

#' Check that an archive or compressed file is complete
#'
#' Returns `NA_character_` for an intact file or an unrecognised format, else
#' the reason.
#' @noRd
.check_file_integrity <- function(path, final_path = path) {
  if (!file.exists(path)) {
    return("file missing")
  }
  sz <- file.size(path)
  is_data_ext <- grepl(
    "\\.(gz|bgz|bz2|xz|tar|tgz|zip|rds|rda|rdata|h5|hdf5|h5ad|h5mu|loom|mtx|parquet)$",
    final_path,
    ignore.case = TRUE
  )
  if (is.na(sz) || sz == 0) {
    return(if (is_data_ext) "empty file (0 bytes)" else NA_character_)
  }
  id <- .integrity_id(path, final_path)
  if (identical(.integrity_ok_cache[[id$key]], id$stamp)) {
    return(NA_character_)
  }
  head_raw <- tryCatch(
    {
      con <- file(path, "rb")
      on.exit(close(con), add = TRUE)
      readBin(con, "raw", 32L)
    },
    error = function(e) raw(0)
  )
  if (length(head_raw) == 0L) {
    return(if (is_data_ext) "unreadable file" else NA_character_)
  }
  err <- NA_character_
  if (length(head_raw) >= 2L && identical(head_raw[1:2], as.raw(c(0x1f, 0x8b)))) {
    err <- .check_gzip_file(path, head_raw)
  } else if (length(head_raw) >= 3L && identical(head_raw[1:3], charToRaw("BZh"))) {
    err <- .check_stream_file(path, "bz2")
  } else if (length(head_raw) >= 6L && identical(head_raw[1:6], as.raw(c(0xfd, 0x37, 0x7a, 0x58, 0x5a, 0x00)))) {
    err <- .check_stream_file(path, "xz")
  } else if (length(head_raw) >= 8L && identical(head_raw[1:8], as.raw(c(0x89, 0x48, 0x44, 0x46, 0x0d, 0x0a, 0x1a, 0x0a)))) {
    err <- .check_hdf5_file(path)
  } else if (length(head_raw) >= 4L &&
    identical(head_raw[1:4], as.raw(c(0x50, 0x4b, 0x03, 0x04))) &&
    grepl("\\.zip$", final_path, ignore.case = TRUE)) {
    err <- .check_zip_file(path)
  } else if (is_data_ext) {
    ascii_bytes <- head_raw[head_raw >= as.raw(0x09) & head_raw <= as.raw(0x7e)]
    if (length(ascii_bytes) >= 5L) {
      ascii <- rawToChar(ascii_bytes)
      if (grepl("^\\s*<(?:!doctype\\s+html|html\\b)", ascii, ignore.case = TRUE, perl = TRUE, useBytes = TRUE)) {
        err <- "HTML error page received instead of data file"
      }
    }
    if (is.na(err) && grepl("\\.(gz|bgz)$", final_path, ignore.case = TRUE) && any(head_raw == as.raw(0x00))) {
      err <- "corrupted gzip archive (invalid header)"
    }
  }
  if (is.na(err)) {
    .mark_intact(path, final_path)
  }
  err
}

#' Verify a whole gzip stream, multi-member bgzip included
#' @noRd
.check_gzip_file <- function(path, head_raw = NULL) {
  sz <- file.size(path)
  if (is.na(sz) || sz < 18) {
    return("truncated gzip archive")
  }
  if (.Platform$OS.type == "unix" && nzchar(Sys.which("gzip"))) {
    status <- suppressWarnings(system2("gzip", c("-t", shQuote(path)), stdout = FALSE, stderr = FALSE))
    return(if (identical(as.integer(status), 0L)) NA_character_ else "corrupted or truncated gzip archive")
  }
  # no gzip binary (Windows): compare the length with the ISIZE trailer
  res <- tryCatch(
    {
      con <- gzfile(path, "rb")
      on.exit(close(con), add = TRUE)
      total <- 0
      repeat {
        buf <- readBin(con, "raw", 4L * 1024L^2)
        n <- length(buf)
        if (n == 0L) break
        total <- total + n
      }
      # bgzip: ISIZE covers only the last block
      is_bgzip <- length(head_raw) >= 14L &&
        bitwAnd(as.integer(head_raw[4]), 4L) != 0L &&
        identical(head_raw[13:14], as.raw(c(0x42, 0x43)))
      if (!is_bgzip && (total %% 2^32) != .gzip_isize(path)) {
        return("truncated gzip archive (size mismatch)")
      }
      NA_character_
    },
    error = function(e) "corrupted or truncated gzip archive",
    warning = function(w) "corrupted or truncated gzip archive"
  )
  res
}

#' Verify bzip2 or xz streams by reading to EOF
#' @noRd
.check_stream_file <- function(path, kind = c("bz2", "xz")) {
  kind <- match.arg(kind)
  opener <- if (identical(kind, "bz2")) bzfile else xzfile
  tryCatch(
    {
      con <- opener(path, "rb")
      on.exit(close(con), add = TRUE)
      while (length(readBin(con, "raw", 4L * 1024L^2)) > 0L) {}
      NA_character_
    },
    error = function(e) paste0("corrupted or truncated ", kind, " archive"),
    warning = function(w) paste0("corrupted or truncated ", kind, " archive")
  )
}

#' Compare an HDF5 file's length with its superblock EOF address
#' @noRd
.check_hdf5_file <- function(path) {
  sz <- file.size(path)
  head <- tryCatch(
    {
      con <- file(path, "rb")
      on.exit(close(con), add = TRUE)
      raw_bytes <- readBin(con, "raw", 72L)
      if (length(raw_bytes) < 72L) {
        return(NULL)
      }
      raw_bytes[9:72]
    },
    error = function(e) NULL
  )
  if (is.null(head)) {
    return("truncated HDF5 file")
  }
  ver <- as.integer(head[1])
  if (ver %in% c(0L, 1L)) {
    offsets <- as.integer(head[6])
    prelude <- if (ver == 0L) 16L else 20L
  } else if (ver %in% c(2L, 3L)) {
    offsets <- as.integer(head[2])
    prelude <- 4L
  } else {
    return(NA_character_)
  }
  if (!offsets %in% c(2L, 4L, 8L)) {
    return(NA_character_)
  }
  start <- prelude + 2L * offsets + 1L
  end <- prelude + 3L * offsets
  if (end > length(head)) {
    return(NA_character_)
  }
  eof_bytes <- as.numeric(head[start:end])
  stored_eof <- sum(eof_bytes * 256^(seq_along(eof_bytes) - 1L))
  if (stored_eof > 0 && !is.na(sz) && sz < stored_eof) {
    return(sprintf("truncated HDF5 file (%.0f bytes on disk, %.0f expected)", as.numeric(sz), as.numeric(stored_eof)))
  }
  NA_character_
}

#' Verify a zip archive's central directory is readable
#' @noRd
.check_zip_file <- function(path) {
  ok <- tryCatch(
    {
      utils::unzip(path, list = TRUE)
      TRUE
    },
    error = function(e) FALSE,
    warning = function(w) FALSE
  )
  if (ok) NA_character_ else "corrupted or truncated zip archive"
}

#' Programs that open several connections to one file, best first, and their state files
#' @noRd
.state_suffix <- c(aria2c = ".aria2", axel = ".st")
.accelerators <- names(.state_suffix)

#' Connections split between the files in flight
#'
#' NCBI throttles on connection count.
#' @noRd
.max_connections <- 8L

#' The download accelerator to use, or `NULL` for curl
#'
#' `SEQOUT_DOWNLOADER` picks one: `"aria2c"`, `"axel"`, `"builtin"`, or
#' `"auto"` (the default) for the first of the two that is on the `PATH` or
#' was put in place by `install_aria2c()`. `"auto"` installs aria2c on first
#' use when there is none, unless `SEQOUT_INSTALL_ARIA2C=false`.
#' @noRd
.external_downloader <- function() {
  want <- tolower(trimws(Sys.getenv("SEQOUT_DOWNLOADER", "auto")))
  if (!nzchar(want)) want <- "auto"
  if (identical(want, "builtin")) {
    return(NULL)
  }
  if (!want %in% c("auto", .accelerators)) {
    cli::cli_abort("{.envvar SEQOUT_DOWNLOADER} is {.val {want}}: use one of {.val {c('auto', .accelerators, 'builtin')}}.")
  }
  if (identical(want, "auto") && is.null(.tool_path("aria2c"))) .offer_aria2c()
  for (tool in if (identical(want, "auto")) .accelerators else want) {
    if (!is.null(.tool_path(tool))) {
      return(tool)
    }
  }
  if (!identical(want, "auto")) cli::cli_warn("{.val {want}} is not installed; using curl.")
  NULL
}

#' Install aria2c when there is none, once per session
#'
#' `SEQOUT_INSTALL_ARIA2C=false` turns the install off.
#' @noRd
.offer_aria2c <- function() {
  if (isTRUE(.seqout_state$aria2c_offered)) {
    return(invisible())
  }
  .seqout_state$aria2c_offered <- TRUE
  if (tolower(Sys.getenv("SEQOUT_INSTALL_ARIA2C")) %in% c("0", "false", "no")) {
    return(invisible())
  }
  # a machine that cannot reach the release pays for it on every session
  if (.aria2_failed_recently()) {
    return(invisible())
  }
  cli::cli_inform(c(
    i = "Installing aria2c for faster downloads; {.envvar SEQOUT_INSTALL_ARIA2C}=false turns this off."
  ))
  tryCatch(install_aria2c(), error = function(e) {
    .note_aria2_failure()
    cli::cli_warn(c(
      "aria2c was not installed: {conditionMessage(e)}",
      i = "It is not tried again today; {.fn InstallAria2c} tries at once."
    ))
  })
  invisible()
}

#' Run aria2c or axel on the files it can take
#'
#' Each file is written beside its destination under the tool's own name
#' (`x.gz.aria2c`), where the tool resumes it from its own state file, and
#' becomes the `.part` only when whole: a `.part` is curl's and holds a plain
#' prefix of the file, which a segmented download is not.
#'
#' @return Which files arrived whole and were renamed to `parts`.
#' @noRd
.accelerate <- function(urls, paths, parts, quiet = TRUE) {
  done <- rep(FALSE, length(urls))
  tool <- .external_downloader()
  if (is.null(tool) || length(urls) == 0L) {
    return(done)
  }
  # axel takes one file per process. Past a few files curl's parallel transfers win
  if (identical(tool, "axel") && length(urls) > .max_connections) {
    return(done)
  }
  state <- .state_suffix[[tool]]
  scratch <- paste0(paths, ".", tool)
  # without its state file a segmented download looks like a prefix
  unlink(scratch[file.exists(scratch) & !file.exists(paste0(scratch, state))])
  workers <- min(length(urls), .download_batch, .max_connections)
  per_file <- max(1L, .max_connections %/% workers)
  # never ftp://: aria2c exits clean with wrong bytes when one run takes two
  # files from an FTP host. NCBI and ENA serve the same paths over HTTPS
  from <- sub("^ftp://", "https://", urls)
  ok <- .run_accelerator(tool, from, scratch, workers, per_file, quiet)
  ok <- ok & file.exists(scratch) & !file.exists(paste0(scratch, state))
  if (any(ok)) {
    unlink(parts[ok])
    file.rename(scratch[ok], parts[ok])
  }
  done[ok] <- TRUE
  if (!quiet && any(!done)) {
    cli::cli_alert_info("{tool} left {sum(!done)} of {length(urls)} file{?s}; curl takes {?it/them}")
  }
  done
}

#' One run of the tool, and which files it says it finished
#' @noRd
.run_accelerator <- function(tool, urls, scratch, workers, per_file, quiet) {
  out <- if (quiet) FALSE else ""
  tool_name <- tool
  tool <- .tool_path(tool) %||% tool
  if (identical(tool_name, "axel")) {
    # one file per process, one after another: axel takes no list
    return(vapply(seq_along(urls), function(i) {
      args <- c(
        paste0("--user-agent=", .user_agent()),
        paste0("--num-connections=", workers * per_file),
        paste0("--output=", scratch[i]),
        if (quiet) "-q" else "--alternate",
        urls[i]
      )
      identical(suppressWarnings(system2(tool, shQuote(args), stdout = out, stderr = out)), 0L)
    }, logical(1)))
  }
  listing <- tempfile(fileext = ".txt")
  unfinished <- tempfile(fileext = ".txt")
  on.exit(unlink(c(listing, unfinished)), add = TRUE)
  writeLines(paste0(urls, "\n  dir=", dirname(scratch), "\n  out=", basename(scratch)), listing)
  args <- c(
    paste0("--user-agent=", .user_agent()),
    paste0("--input-file=", listing),
    # what did not finish is written here on the way out
    paste0("--save-session=", unfinished),
    paste0("--max-concurrent-downloads=", workers),
    paste0("--max-connection-per-server=", per_file), paste0("--split=", per_file),
    "--min-split-size=1M", "--continue=true", "--auto-file-renaming=false",
    "--file-allocation=none", "--auto-save-interval=5",
    "--connect-timeout=30", "--timeout=60",
    "--max-tries=5", "--retry-wait=5",
    "--summary-interval=0", "--console-log-level=warn"
  )
  suppressWarnings(system2(tool, shQuote(args), stdout = out, stderr = out))
  # no list of what is left means aria2c did not exit on its own
  if (!file.exists(unfinished)) {
    return(rep(FALSE, length(urls)))
  }
  left <- readLines(unfinished, warn = FALSE)
  !urls %in% left
}

#' Whether a failure can clear on its own
#'
#' NCBI answers 503 when many files are requested at once.
#' @noRd
.is_transient <- function(reason) {
  !is.na(reason) & (!startsWith(reason, "HTTP ") | grepl("^HTTP (408|429|5[0-9]{2})$", reason))
}

#' Fetch in groups to bound queued work
#'
#' Batch transfers to bound curl handles and avoid queue refusals.
#' @noRd
.fetch_batched <- function(urls, paths, resume, quiet) {
  reason <- rep(NA_character_, length(urls))
  groups <- split(seq_along(urls), ceiling(seq_along(urls) / .download_batch))
  for (at in groups) {
    res <- curl::multi_download(
      urls[at], paths[at],
      resume = resume, progress = !quiet, connecttimeout = .connect_timeout
    )
    reason[at] <- .download_reason(res)
  }
  reason
}

#' Wait before the next request to a throttled archive
#' @noRd
.retry_pause <- function(attempt) Sys.sleep(2 * attempt)

#' @noRd
.download_batch <- 50L

#' How long to wait for a throttled archive to accept a connection
#'
#' Longer waits keep queued transfers from early failure.
#' @noRd
.connect_timeout <- 60L

#' Give a bare host/path an explicit scheme
#'
#' Bare ENA `fastq_ftp` paths make curl choose FTP and skip HTTPS retry.
#' Prefix HTTPS so range requests and resume work.
#' @noRd
.with_scheme <- function(urls) {
  bare <- !grepl("^[a-z][a-z0-9+.-]*://", urls, ignore.case = TRUE)
  urls[bare] <- paste0("https://", urls[bare])
  urls
}

#' Why each download failed, `NA` where it did not
#'
#' HTTP errors write error pages to disk, so status codes must count as failures.
#' @noRd
.download_reason <- function(res) {
  reason <- res$error
  status <- res$status_code
  if (is.null(status)) {
    return(reason)
  }
  bad <- is.na(reason) & !is.na(status) & status >= 400
  reason[bad] <- paste("HTTP", status[bad])
  reason
}

#' Download the Parquet dump
#'
#' Fetches `.parquet` files for the Parquet backend. Existing files are skipped.
#' HEAD sizes are reported before transfer when available.
#'
#' @param con A `seqout_connection`. The files come from the dump location of
#'   the connection: `<base_url>/data`, or the `data_dir` URL of a Parquet
#'   connection. The dump location must be a URL.
#' @param dest_dir Directory to write into, created when missing. There is no
#'   default, so nothing lands in the working directory unasked.
#' @param tables Which tables to fetch. The default, `NULL`, fetches all of
#'   them. See [tables()].
#' @param overwrite Fetch a file even when it is already on disk.
#' @param quiet Suppress progress messages.
#'
#' @return The paths of the downloaded files, invisibly.
#'
#' @seealso [seqout_connect()] to read the result, and [cache_table()] to keep
#'   one table in local DuckDB storage.
#'
#' @export
#' @examples
#' \dontrun{
#' # two common tables
#' DownloadDump(
#'   dest_dir = file.path(tempdir(), "seqout-dump"),
#'   tables = c("unified_metadata", "geo_series")
#' )
#'
#' con <- SeqoutConnect("parquet", data_dir = file.path(tempdir(), "seqout-dump"))
#' Query("SELECT count(*) FROM unified_metadata", con = con)
#' SeqoutClose(con)
#' }
download_dump <- function(con = .con(), dest_dir, tables = NULL,
                          overwrite = FALSE, quiet = FALSE) {
  .check_connection(con)
  rlang::check_required(dest_dir)
  tables <- tables %||% con$tables
  unknown <- setdiff(tables, con$tables)
  if (length(unknown) > 0) {
    cli::cli_abort(c(
      "Not a Seqout table: {.val {unknown}}.",
      "i" = "See {.fn tables} for the names."
    ))
  }

  urls <- paste0(con$data_url, "/", tables, ".parquet")
  if (!quiet) {
    .report_dump_size(urls, tables)
  }
  .download_files(
    urls, dest_dir,
    names = paste0(tables, ".parquet"),
    overwrite = overwrite, quiet = quiet
  )
}

#' Report transfer size before download
#'
#' HEAD failures leave the download allowed.
#' @noRd
.report_dump_size <- function(urls, tables) {
  bytes <- vapply(urls, .remote_bytes, numeric(1), USE.NAMES = FALSE)
  total <- sum(bytes, na.rm = TRUE)
  if (total <= 0) {
    cli::cli_alert_info("Fetching {length(tables)} table{?s}.")
    return(invisible(NULL))
  }
  size <- .pretty_bytes(total)
  cli::cli_alert_info("Fetching {length(tables)} table{?s}, {size}.")
  invisible(NULL)
}

#' @noRd
.remote_bytes <- function(url) {
  head <- tryCatch(
    curl::curl_fetch_memory(url, curl::new_handle(nobody = TRUE, timeout = 30)),
    error = function(e) NULL
  )
  if (is.null(head) || head$status_code >= 400) {
    return(NA_real_)
  }
  n <- sub(
    ".*[Cc]ontent-[Ll]ength: *([0-9]+).*", "\\1",
    rawToChar(head$headers)
  )
  suppressWarnings(as.numeric(n))
}

#' Download the supplementary files of an accession
#'
#' Downloads processed files: matrices, annotations and archives.
#' Samples stay scoped to their own files.
#'
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#' @param accession A series, study or sample accession. A run, experiment,
#'   BioSample or submission accession aborts, and the error names its project.
#' @param dest_dir Directory to write into, created when missing. There is no
#'   default, so nothing lands in the working directory unasked.
#' @param quiet Suppress progress messages.
#'
#' @return The paths of the downloaded files, invisibly.
#'
#' @export
#' @examples
#' \dontrun{
#' DownloadSupplementary("GSE168652", "GSE168652") # series files and every sample's
#' DownloadSupplementary("GSM8433846", "GSM8433846") # that one sample's
#' DownloadSupplementary("E-MTAB-11467", "E-MTAB-11467") # processed archives and raw
#' }
download_supplementary <- function(accession, dest_dir, quiet = FALSE, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)
  rlang::check_required(dest_dir)

  accession <- trimws(accession)
  kind <- accession_kind(accession)
  if (is.na(kind)) {
    shapes <- .sq_shapes
    cli::cli_abort(c(
      "{.val {accession}} is not an accession this library recognises.",
      "i" = "Expected one of: {shapes}"
    ))
  }
  # a wider scope writes the whole study under one record's name
  if (!kind %in% c(.root_entities, "sample")) {
    project <- tryCatch(seqout_get(accession, con = con)$project, error = function(e) NULL)
    cli::cli_abort(c(
      "{accession} is a {kind}; supplementary files belong to its project.",
      "i" = if (!is.null(project)) {
        "Ask for that instead: {.code download_supplementary(\"{project}\", dest_dir)}"
      }
    ))
  }
  urls <- .supplementary_for(con, accession)
  if (length(urls) == 0) {
    cli::cli_alert_warning("{accession} lists no supplementary files.")
    return(invisible(character(0)))
  }
  .download_files(urls, dest_dir, quiet = quiet)
}

#' Every supplementary URL an accession reaches
#'
#' Combines project endpoint, sample files, and GEO or ArrayExpress twins.
#' All twins are additive because split studies carry different files.
#' @noRd
.supplementary_for <- function(con, accession) {
  d <- seqout_get(accession, con = con)
  if (identical(d$kind, "sample")) {
    return(d$supplementary$url)
  }

  project <- d$project
  targets <- if (.in_archive(project, .geo_archives)) {
    project
  } else {
    # files are additive, so keep every linked GEO or ArrayExpress series
    .xrefs_in(con, project, .geo_archives)
  }
  urls <- lapply(targets, function(target) {
    own <- if (identical(target, project)) d else seqout_get(target, con = con)
    c(.supp_endpoint_urls(con, target), own$supplementary$url)
  })
  unique(unlist(urls, use.names = FALSE))
}

#' Accessions cross-referenced from a project that sit in one of `archives`
#' @noRd
.xrefs_in <- function(con, accession, archives) {
  xref <- tryCatch(project_xref(accession, con = con), error = function(e) NULL)
  if (is.null(xref) || nrow(xref) == 0 || !"accession" %in% names(xref)) {
    return(character(0))
  }
  unique(xref$accession[vapply(xref$accession, .in_archive, logical(1), archives)])
}

#' Project-level supplementary URLs, straight from the endpoint
#'
#' Only GEO, ArrayExpress and GEA expose this endpoint.
#' @noRd
.supp_endpoint_urls <- function(con, accession) {
  if (!identical(con$backend, "api") || !.in_archive(accession, .geo_archives)) {
    return(character(0))
  }
  urls <- tryCatch(
    as.character(supplementary_files(accession, con)[["url"]]),
    error = function(e) character(0)
  )
  urls[!is.na(urls)]
}

#' List a project's supplementary files, with Excel gene-corruption scan results
#'
#' Only GEO, ArrayExpress and DDBJ GEA projects expose this endpoint. Each row's
#' `gene_corruption` is `NULL` until the file is scanned for Excel's
#' gene-symbol-to-date autocorrupt bug (e.g. "SEPT1" -> "1-Sep"). `NULL` means
#' no data, not a clean result.
#'
#' @param accession A GEO (`GSE`), ArrayExpress (`E-*`) or DDBJ GEA
#'   (`E-GEAD-*`) accession.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble with one row per supplementary file: `accession`, `source`,
#'   `url`, `filename`, `path`, `download_command`, and `gene_corruption` (a
#'   list-column, each element `NULL` or a list with `n_hits`, `kinds`,
#'   `examples`, `checked_at`).
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' supplementary_files("GSE139368")
#' }
supplementary_files <- function(accession, con = .con()) {
  .need_api(con, "supplementary_files",
    why = "There is no supplementary-file scan table in the dump."
  )
  rlang::check_required(accession)
  res <- .api_get(con, paste0("/project/", accession, "/supplementary"))
  .records_to_tibble(.as_record_list(res$files %||% list()))
}

#' Download the read files of an accession
#'
#' Runs download their own files. Larger accessions download all resolved runs.
#' Default mode order is fastq, full SRA, then SRA lite.
#' Published checksums are verified.
#'
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#' @param accession Any accession Seqout holds.
#' @param dest_dir Directory to write into, created when missing. There is no
#'   default, so nothing lands in the working directory unasked.
#' @param mode Which copy to take: `"fastq"`, `"sra"` (NCBI's full-quality
#'   copy) or `"sra_lite"` (the same reads with binned quality scores). `NULL`
#'   takes the first each run offers, in that order.
#' @param quiet Suppress progress messages.
#'
#' @return The paths of the downloaded files, invisibly.
#'
#' @export
#' @examples
#' \dontrun{
#' DownloadRuns("SRR12012336", "SRR12012336") # one run
#' DownloadRuns("SRP267291", "SRP267291") # every run of a study
#' DownloadRuns("SRP150719", "SRP150719", mode = "fastq") # insist on ENA fastq
#' }
download_runs <- function(accession, dest_dir, mode = NULL,
                          quiet = FALSE, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)
  rlang::check_required(dest_dir)

  accession <- trimws(accession)
  if (!is.null(mode)) {
    if (mode %in% .run_paid_modes) {
      cli::cli_abort(c(
        "{.val {mode}} names the same reads in a requester-pays bucket, which curl cannot fetch.",
        "i" = "Use {.val sra} for the same copy over anonymous HTTPS."
      ))
    }
    mode <- match.arg(mode, names(.run_modes))
  }
  runs <- seqout_get(accession, con = con)$runs
  if (!is.data.frame(runs) || nrow(runs) == 0) {
    cli::cli_alert_warning("{accession} has no runs.")
    return(invisible(character(0)))
  }

  picked <- .pick_run_files(runs, mode %||% .run_auto_order)
  found <- !is.na(picked$source)
  if (!any(found)) {
    cli::cli_abort(c(
      "No run of {accession} is served as {.val {mode %||% 'any downloadable copy'}}.",
      "i" = "URL columns present: {.val {intersect(names(runs), unlist(.run_modes))}}"
    ))
  }

  .warn_run_choice(accession, runs, picked, mode, dest_dir, found)
  .download_files(
    unlist(picked$urls[found], use.names = FALSE),
    dest_dir,
    names = unlist(picked$names[found], use.names = FALSE),
    md5 = unlist(picked$md5[found], use.names = FALSE),
    quiet = quiet
  )
}

#' Warn when download mode is inferred or an accession resolves to a whole study
#' @noRd
.warn_run_choice <- function(accession, runs, picked, mode, dest_dir, found) {
  if (is.null(mode)) {
    counts <- table(picked$source[found])
    chosen <- paste0(counts, " from ", names(counts), collapse = ", ")
    cli::cli_warn(c(
      "No {.arg mode} given; taking the first copy each run offers.",
      "i" = "{chosen}."
    ))
  }
  kind <- accession_kind(accession)
  if (kind %in% .root_entities) {
    size <- .pretty_bytes(sum(unlist(picked$bytes), na.rm = TRUE))
    scale <- paste0(sum(found), " run", if (sum(found) != 1) "s" else "")
    if (!is.na(size)) {
      scale <- paste0(scale, ", ", size)
    }
    one <- picked$ids[found][1]
    cli::cli_warn(c(
      "{accession} is a {kind}: this downloads all of it ({scale}) into {.path {dest_dir}}.",
      "i" = if (!is.na(one)) "For a single run, name it: {.code download_runs(\"{one}\", dest_dir)}."
    ))
  }
  if (any(!found)) {
    # cli quantity must use the same count on both branches
    cli::cli_warn(
      "{sum(!found)} of {length(found)} run{?s} {cli::qty(sum(!found))}{?has/have} no downloadable copy and {?is/are} skipped."
    )
  }
}

#' The three forms a run's reads come in, and where each is served
#'
#' Modes name read copies. Columns under a mode name host choices, best first.
#' `ncbi_sra_url_aws` is anonymous and resumable.
#' @noRd
.run_modes <- list(
  fastq = "fastq_ftp",
  sra = c("ncbi_sra_url_aws", "ncbi_sra_normalized_url", "sra_ftp"),
  sra_lite = c("ncbi_sra_lite_url", "ncbi_sra_url")
)

#' Preference order when the caller names no mode
#'
#' Fastq needs no conversion. SRA lite bins quality scores.
#' @noRd
.run_auto_order <- c("fastq", "sra", "sra_lite")

#' Requester-pays read modes
#'
#' `s3` and `gcs` bill the caller and cannot be fetched anonymously.
#' @noRd
.run_paid_modes <- c("s3", "gcs")

#' Checksums and sizes, by the column the URL came from
#'
#' Archive-owned copies publish checksums. NCBI SRA copies do not.
#' @noRd
.run_md5_of <- c(fastq_ftp = "fastq_md5", sra_ftp = "sra_md5")

#' @noRd
.run_bytes_of <- c(
  fastq_ftp = "fastq_bytes",
  sra_ftp = "sra_bytes",
  ncbi_sra_url_aws = "ncbi_sra_normalized_bytes",
  ncbi_sra_normalized_url = "ncbi_sra_normalized_bytes",
  ncbi_sra_lite_url = "ncbi_sra_lite_bytes",
  ncbi_sra_url = "ncbi_sra_lite_bytes"
)

#' The run accession of each row, whichever column carries it
#' @noRd
.run_ids <- function(runs) {
  for (column in c("run_accession", "accession", "run")) {
    if (column %in% names(runs)) {
      return(as.character(runs[[column]]))
    }
  }
  rep(NA_character_, nrow(runs))
}

#' Choose one source per run, in the given order of preference
#'
#' Runs with no downloadable copy keep `NA` so skips can be reported.
#' @noRd
.pick_run_files <- function(runs, modes) {
  ids <- .run_ids(runs)
  urls <- vector("list", nrow(runs))
  dest <- vector("list", nrow(runs))
  md5 <- vector("list", nrow(runs))
  bytes <- vector("list", nrow(runs))
  source <- rep(NA_character_, nrow(runs))

  for (mode in modes) {
    for (from in .run_modes[[mode]] %||% character(0)) {
      if (!from %in% names(runs)) {
        next
      }
      values <- as.character(runs[[from]])
      take <- which(is.na(source) & !is.na(values) & nzchar(values))
      for (i in take) {
        # a paired run packs both mates into one cell, checksums in the same order
        found <- unlist(strsplit(values[i], ";", fixed = TRUE))
        urls[[i]] <- found
        dest[[i]] <- .run_dest_names(ids[i], found, mode)
        md5[[i]] <- .run_per_file(runs, i, unname(.run_md5_of[from]), length(found))
        bytes[[i]] <- suppressWarnings(as.numeric(
          .run_per_file(runs, i, unname(.run_bytes_of[from]), length(found))
        ))
        source[i] <- mode
      }
    }
  }
  list(ids = ids, urls = urls, names = dest, md5 = md5, bytes = bytes, source = source)
}

#' One `;`-joined per-run column split into one value per file, `NA` where the
#' column is absent or its list does not line up with the `n` URLs
#' @noRd
.run_per_file <- function(runs, i, column, n) {
  if (is.na(column) || !column %in% names(runs)) {
    return(rep(NA_character_, n))
  }
  found <- unlist(strsplit(as.character(runs[[column]][i]), ";", fixed = TRUE))
  if (length(found) != n) {
    return(rep(NA_character_, n))
  }
  found
}

#' The files each run downloads as, with no download
#'
#' One row per file: a paired run gives two. Uses the same choice of copy as
#' [download_runs()], so this is what that call fetches.
#'
#' @param x A runs table (e.g. `seqout_get(acc)$runs`) or any accession
#'   Seqout holds.
#' @inheritParams download_runs
#'
#' @return A tibble with `run`, `mode`, `url`, `name` (the file name on disk),
#'   `bytes` and `md5`. `bytes`/`md5` are `NA` where the archive publishes
#'   none. Runs with no downloadable copy are left out.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' files <- RunFiles("SRP148597", mode = "fastq")
#' sum(files$bytes, na.rm = TRUE) / 1e9 # GB to fetch
#' "SRR7191948" |> RunFiles()
#' }
run_files <- function(x, mode = NULL, con = .con()) {
  rlang::check_required(x)
  if (!is.null(mode)) mode <- match.arg(mode, names(.run_modes))
  runs <- if (is.data.frame(x)) x else seqout_get(trimws(x), con = con)$runs
  if (!is.data.frame(runs) || nrow(runs) == 0) {
    runs <- tibble::tibble(run_accession = character())
  }
  picked <- .pick_run_files(runs, mode %||% .run_auto_order)
  keep <- which(!is.na(picked$source))
  n <- lengths(picked$urls[keep])
  tibble::tibble(
    run = rep(picked$ids[keep], n), mode = rep(picked$source[keep], n),
    url = as.character(unlist(picked$urls[keep])),
    name = as.character(unlist(picked$names[keep])),
    bytes = as.numeric(unlist(picked$bytes[keep])),
    md5 = as.character(unlist(picked$md5[keep]))
  )
}

#' What each run file is called on disk
#'
#' ENA names already include run and mate suffixes. NCBI SRA copies need `.sra`.
#' @noRd
.run_dest_names <- function(id, urls, mode) {
  if (identical(mode, "fastq") || is.na(id)) {
    return(basename(urls))
  }
  if (length(urls) == 1) {
    return(paste0(id, ".sra"))
  }
  paste0(id, "_", seq_along(urls), ".sra")
}

#' @noRd
.pretty_bytes <- function(n) {
  if (!is.finite(n) || n <= 0) {
    return(NA_character_)
  }
  units <- c("B", "kB", "MB", "GB", "TB", "PB")
  i <- min(length(units), floor(log(n, 1000)) + 1)
  paste0(round(n / 1000^(i - 1), 1), " ", units[i])
}

#' Download the alignment files a submitter sent
#'
#' Fetches submitter BAMs aligned to their chosen reference.
#'
#' Requester-pays files are named with the command to fetch them.
#'
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#' @param accession Any accession Seqout holds. Resolved to its study, since
#'   the archive files alignments against one.
#' @param dest_dir Directory to write into, created when missing. There is no
#'   default, so nothing lands in the working directory unasked.
#' @param quiet Suppress progress messages.
#'
#' @return The paths of the downloaded files, invisibly.
#'
#' @seealso [download_runs()] for the reads, and `seqout_get(x)$bams` to see
#'   what exists before you fetch any of it.
#'
#' @export
#' @examples
#' \dontrun{
#' SeqoutGet("SRP071083")$bams # requester-pays inventory
#' DownloadBAMs("SRP071083", "SRP071083")
#' }
download_bams <- function(accession, dest_dir, quiet = FALSE, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)
  rlang::check_required(dest_dir)

  accession <- trimws(accession)
  bams <- seqout_get(accession, con = con)$bams
  if (!is.data.frame(bams) || nrow(bams) == 0) {
    cli::cli_alert_warning("{accession} has no submitted alignment files.")
    return(invisible(character(0)))
  }

  # the rest are served only to an account that agrees to pay the egress
  urls <- .first_nonempty(bams$url, bams$https_url)
  open <- !is.na(urls)
  if (any(!open)) {
    .warn_paid_bams(bams[!open, , drop = FALSE], nrow(bams), accession)
  }
  if (!any(open)) {
    return(invisible(character(0)))
  }
  .download_files(
    urls[open], dest_dir,
    names = .bam_names(bams)[open], md5 = bams$md5[open], quiet = quiet
  )
}

#' @noRd
.first_nonempty <- function(...) {
  columns <- list(...)
  out <- rep(NA_character_, length(columns[[1]]))
  for (column in columns) {
    value <- as.character(column %||% rep(NA_character_, length(out)))
    take <- is.na(out) & !is.na(value) & nzchar(value)
    out[take] <- value[take]
  }
  out
}

#' Name requester-pays files and how to fetch them
#' @noRd
.warn_paid_bams <- function(paid, total, accession) {
  example <- paid$s3_url[!is.na(paid$s3_url)][1]
  cli::cli_warn(c(
    "{nrow(paid)} of {total} alignment file{?s} {cli::qty(nrow(paid))}{?is/are} in requester-pays storage and cannot be fetched anonymously.",
    "i" = if (!is.na(example)) {
      "Reading {?it/them} bills your own account: {.code aws s3 cp --request-payer requester {example} .}"
    },
    "i" = "The full list, with sizes and checksums, is {.code seqout_get(\"{accession}\")$bams}."
  ))
}

#' Submitters name their own files, so two runs can send the same name
#' @noRd
.bam_names <- function(bams) {
  out <- as.character(bams$filename)
  dup <- duplicated(out) | duplicated(out, fromLast = TRUE)
  out[dup] <- paste0(bams$run_accession[dup], "_", out[dup])
  out
}
