#' The pinned static aria2c build
#'
#' Mirrors `python/src/seqout/aria2.py`: the same builds and checksums. A new
#' release is a new table: the binary is run with the user's rights, so
#' nothing unpinned is ever unpacked.
#' @noRd
.aria2_release <- "static-1.37.0-1"

#' Each build's archive and its SHA-256
#'
#' Linux and macOS are static builds. Windows is the aria2 project's own.
#' @noRd
.aria2_builds <- local({
  static <- paste0("https://github.com/saketkc/aria2/releases/download/", .aria2_release, "/aria2c-")
  upstream <- "https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-"
  list(
    "linux-x86_64" = c(url = paste0(static, "linux-x86_64.tar.gz"), sha256 = "6fb140bc2495200700bb32a66641e1f844223d193c90451960a372cff898d7b1"),
    "linux-aarch64" = c(url = paste0(static, "linux-aarch64.tar.gz"), sha256 = "0064e386d855af4c30bb37fbdb3aabe6e2d0e827af79dc33f4d11895b4363290"),
    "macos-x86_64" = c(url = paste0(static, "macos-x86_64.tar.gz"), sha256 = "7f638743cbf4f5342199c4c7160cf4a969f96d5e62b16be01e5b437216e70fcd"),
    "macos-arm64" = c(url = paste0(static, "macos-arm64.tar.gz"), sha256 = "6385be060afff9ca711ea39b040eb988362d3382cabb967ce6b7f54b8971b1a4"),
    "windows-x86_64" = c(url = paste0(upstream, "64bit-build1.zip"), sha256 = "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288"),
    "windows-x86" = c(url = paste0(upstream, "32bit-build1.zip"), sha256 = "35f6514cc5dd7e98a87b3c4c2d25a0754b9b063dbe59bc0f22d483464f61e5b6")
  )
})

#' The build for this machine, or `NULL` when there is none
#' @noRd
.aria2_target <- function(info = Sys.info()) {
  system <- c(Linux = "linux", Darwin = "macos", Windows = "windows")[info[["sysname"]]]
  machine <- c(
    x86_64 = "x86_64", amd64 = "x86_64", "x86-64" = "x86_64", arm64 = "arm64", aarch64 = "arm64",
    x86 = "x86", i386 = "x86", i686 = "x86"
  )[tolower(info[["machine"]])]
  if (identical(unname(system), "linux") && identical(unname(machine), "arm64")) machine <- "aarch64"
  target <- paste0(system, "-", machine)
  if (target %in% names(.aria2_builds)) target else NULL
}

#' @noRd
.aria2_binary <- function(sysname = Sys.info()[["sysname"]]) {
  if (identical(sysname, "Windows")) "aria2c.exe" else "aria2c"
}

#' @noRd
.aria2_dir <- function() {
  file.path(tools::R_user_dir("seqout", "data"), "tools", .aria2_release)
}

#' This client's tools directory, then the Python client's for the same build
#' @noRd
.aria2_dirs <- function() {
  windows <- identical(Sys.info()[["sysname"]], "Windows")
  xdg <- Sys.getenv("XDG_DATA_HOME", "")
  shared <- if (nzchar(xdg)) {
    xdg
  } else if (windows) {
    local_app <- Sys.getenv("LOCALAPPDATA", "")
    if (nzchar(local_app)) local_app else path.expand("~")
  } else {
    file.path(path.expand("~"), ".local", "share")
  }
  c(.aria2_dir(), file.path(shared, "seqout", "tools", .aria2_release))
}

#' The aria2c that `install_aria2c()` put in place, by either client
#' @noRd
.aria2c_path <- function() {
  candidates <- file.path(.aria2_dirs(), .aria2_binary())
  found <- candidates[file.access(candidates, 1L) == 0L]
  if (length(found)) found[1] else NULL
}

#' How long a failed automatic install holds off the next one, in seconds
#' @noRd
.aria2_retry_after <- 24 * 60 * 60

#' Whether an automatic install failed within the last day, in either client
#'
#' The marker is `<release>.failed` beside the tools directory, as in
#' `python/src/seqout/aria2.py`. Only the automatic install reads it:
#' `install_aria2c()` called by hand always tries.
#' @noRd
.aria2_failed_recently <- function() {
  age <- as.numeric(difftime(Sys.time(), file.mtime(paste0(.aria2_dirs(), ".failed")), units = "secs"))
  any(!is.na(age) & age < .aria2_retry_after)
}

#' Leave the marker that spares every new session the same failed install
#' @noRd
.note_aria2_failure <- function() {
  marker <- paste0(.aria2_dir(), ".failed")
  dir.create(dirname(marker), recursive = TRUE, showWarnings = FALSE)
  # a marker that cannot be written only means one more try
  suppressWarnings(file.create(marker))
  invisible()
}

#' Where a download tool is: on the `PATH`, or installed by `install_aria2c()`
#' @noRd
.tool_path <- function(tool) {
  found <- unname(Sys.which(tool))
  if (nzchar(found)) {
    return(found)
  }
  if (identical(tool, "aria2c")) .aria2c_path() else NULL
}

#' Compute a file's SHA-256 hex digest on any R >= 4.1
#' @noRd
.sha256_file <- function(path) {
  if (exists("sha256sum", envir = asNamespace("tools"), inherits = FALSE)) {
    return(tolower(unname(get("sha256sum", envir = asNamespace("tools"))(path))))
  }
  if (requireNamespace("openssl", quietly = TRUE)) {
    con <- file(path, open = "rb")
    on.exit(close(con), add = TRUE)
    return(tolower(as.character(openssl::sha256(con))))
  }
  cli::cli_abort(
    "Checking the download needs R >= 4.5.0 ({.fn tools::sha256sum}) or the {.pkg openssl} package."
  )
}

#' Install the aria2c download accelerator
#'
#' Downloads an `aria2c` for this machine (Linux, macOS or Windows) into the package's own data
#' directory, [tools::R_user_dir()]. Downloads then open several connections
#' to each file. The archive comes from
#' a pinned release and is unpacked only if its SHA-256 is the one recorded in
#' the package. The check needs R 4.5.0 or later, or the openssl package.
#' Nothing else on the machine is changed.
#'
#' An `aria2c` or `axel` already on the `PATH` is used without this. The
#' environment variable `SEQOUT_DOWNLOADER` chooses between `"aria2c"`,
#' `"axel"`, `"builtin"` (curl) and `"auto"`, the default, which prefers
#' aria2c. The first download installs it when there is none;
#' `SEQOUT_INSTALL_ARIA2C=false` (in `.Renviron`, say) turns that off.
#'
#' @param force Install again over an existing copy.
#'
#' @return The path of the installed `aria2c`, invisibly.
#'
#' @export
#' @examples
#' \dontrun{
#' InstallAria2c()
#' }
install_aria2c <- function(force = FALSE) {
  target <- .aria2_target()
  if (is.null(target)) {
    cli::cli_abort(c(
      "There is no aria2c build for this machine.",
      i = "Install it with a package manager: {.code conda install -c conda-forge aria2}, {.code brew install aria2} or {.code apt install aria2}."
    ))
  }
  have <- .aria2c_path()
  if (!is.null(have) && !force) {
    return(invisible(have))
  }
  dest <- .aria2_dir()
  dir.create(dirname(dest), recursive = TRUE, showWarnings = FALSE)
  tmp <- tempfile("aria2c", tmpdir = dirname(dest))
  dir.create(tmp)
  on.exit(unlink(tmp, recursive = TRUE), add = TRUE)
  build <- .aria2_builds[[target]]
  archive <- file.path(tmp, basename(build[["url"]]))
  .fetch_release(build[["url"]], archive)
  got <- .sha256_file(archive)
  if (!identical(got, build[["sha256"]])) {
    cli::cli_abort("{.file {basename(archive)}} has SHA-256 {got}, not the pinned one.")
  }
  unpacked <- file.path(tmp, "unpacked")
  if (endsWith(archive, ".zip")) utils::unzip(archive, exdir = unpacked) else utils::untar(archive, exdir = unpacked)
  # every archive holds one directory, the binary inside it
  inner <- list.files(unpacked, full.names = TRUE)
  binary <- basename(list.files(inner, pattern = "^aria2c(\\.exe)?$"))
  Sys.chmod(file.path(inner, binary), "0755")
  unlink(dest, recursive = TRUE)
  file.rename(inner, dest)
  cli::cli_alert_success("Installed aria2c to {.path {dest}}")
  invisible(file.path(dest, binary))
}

#' Fetch a release archive. The release host drops a TLS handshake now and then
#'
#' Retried as a download is: a failure that can clear is asked for again
#' after a pause, and a 404 is not.
#' @noRd
.fetch_release <- function(url, path, tries = 3L) {
  for (attempt in seq_len(tries)) {
    failure <- tryCatch(
      {
        curl::curl_download(url, path, quiet = TRUE)
        NULL
      },
      error = function(e) e
    )
    if (is.null(failure)) break
    # curl words a status as "HTTP error 404". .is_transient() reads "HTTP 404"
    reason <- sub("^.*HTTP error ([0-9]{3}).*$", "HTTP \\1", conditionMessage(failure))
    if (attempt == tries || !.is_transient(reason)) stop(failure)
    .retry_pause(attempt)
  }
  invisible(path)
}
