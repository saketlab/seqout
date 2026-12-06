#' Find the study an accession belongs to
#'
#' Resolves a run, experiment or sample to its study or series.
#'
#' @param accession A run, experiment or sample accession.
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   A Parquet connection reads the dump first and asks the REST API when the
#'   dump has no answer.
#'
#' @return The study accession, or `NA_character_` when nothing links back.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' resolve_study("SRR13927092")
#' }
resolve_study <- function(accession, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)

  if (identical(con$backend, "parquet")) {
    if (grepl("^(SRX|DRX|ERX)", accession, ignore.case = TRUE)) {
      df <- .db_query(
        con, "SELECT study FROM sra_experiments WHERE accession = ? LIMIT 1",
        params = list(accession)
      )
      if (nrow(df) > 0) {
        return(df$study[1])
      }
    }
    if (grepl("^(SRR|DRR|ERR|CRR|HRR)", accession, ignore.case = TRUE)) {
      df <- .db_query(
        con,
        "SELECT study_accession AS study FROM run_download_links
         WHERE run_accession = ? LIMIT 1",
        params = list(accession)
      )
      if (nrow(df) > 0) {
        return(df$study[1])
      }
    }
    if (grepl("^GSM", accession, ignore.case = TRUE)) {
      found <- gsm_series(accession, con = con)
      if (!is.na(found)) {
        return(found)
      }
    }
  }

  .rest_study(con, accession)
}

#' Resolve a child accession to its study over REST
#'
#' Lookup route follows accession kind. Full-text search is fallback.
#' Runs resolve through their run record.
#' @noRd
.rest_study <- function(con, accession) {
  up <- toupper(accession)
  if (.accession_kind_is(up, .root_entities)) {
    return(accession)
  }

  found <- if (grepl("^([SED]RR|CRR|HRR)", up)) {
    r <- .quiet_api(con, paste0("/run/", accession))
    r$study_accession %||% r$study %||% NULL
  } else if (grepl("^([SED]RX|CRX|HRX)", up)) {
    # GSA answers on sample-detail. SRA and DDBJ resolve through a run
    from_detail <- .project_of_sample(con, accession)
    if (!is.null(from_detail)) {
      from_detail
    } else {
      runs <- .quiet_api(con, paste0("/experiment/", accession, "/runs"))
      recs <- .as_record_list(runs$runs %||% runs)
      first <- if (length(recs) > 0L) recs[[1]] else NULL
      if (is.null(first)) NULL else .rest_study(con, first$run_accession %||% first$accession)
    }
  } else {
    .project_of_sample(con, accession)
  }

  if (is.null(found) || is.na(found) || !nzchar(found)) {
    found <- .study_by_search(con, accession)
  }
  found %||% NA_character_
}

#' @noRd
.accession_kind_is <- function(accession, entities) {
  row <- .accession_row(accession)
  !is.null(row) && row$entity %in% entities
}

#' @noRd
.quiet_api <- function(con, path, ...) {
  tryCatch(.api_get(con, path, ...), error = function(e) NULL)
}

#' @noRd
.project_of_sample <- function(con, accession) {
  res <- .quiet_api(con, paste0("/accession/", accession, "/project"))
  acc <- res$accession %||% NULL
  if (is.null(acc) || !nzchar(acc)) NULL else acc
}

#' Last resort through full-text index
#' @noRd
.study_by_search <- function(con, accession) {
  res <- .quiet_api(con, "/search", q = accession)
  hits <- .as_record_list(res$results %||% list())
  for (h in hits) {
    acc <- h$accession %||% ""
    if (nzchar(acc) && .accession_kind_is(toupper(acc), .root_entities)) {
      return(acc)
    }
  }
  NULL
}

#' Find the GEO series a sample belongs to
#'
#' Returns one series. A sample that several series list, such as a SuperSeries
#' and its SubSeries, gets only one of them.
#'
#' @param gsm A GEO sample accession (GSM).
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   A Parquet connection reads the dump first and asks the REST API when the
#'   dump has no answer.
#'
#' @return The GSE accession, or `NA_character_`.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' GSMSeries("GSM8994520")
#' }
gsm_series <- function(gsm, con = .con()) {
  .check_connection(con)
  rlang::check_required(gsm)

  if (identical(con$backend, "parquet")) {
    df <- .db_query(
      con,
      paste(
        "SELECT accession FROM geo_series",
        "WHERE json_contains(samples_ref, to_json(?::VARCHAR)) LIMIT 1"
      ),
      params = list(gsm)
    )
    if (nrow(df) > 0) {
      return(df$accession[1])
    }
  }

  tryCatch(
    {
      result <- .api_get(con, paste0("/sample-detail/", gsm))
      # The detail envelope names the series project_accession.
      result$project_accession %||% result$series %||% result$series_ref %||%
        NA_character_
    },
    error = function(e) NA_character_
  )
}

#' Find the sequencing study linked to a series
#'
#' GEO and ArrayExpress runs live under linked sequencing studies.
#' GEA resolves through BioProject.
#'
#' @param accession A series accession (GSE, E-MTAB-N, E-GEAD-N).
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   Cross-references are read from the REST API on either backend. A Parquet
#'   connection reads the project record from the dump.
#'
#' @return The linked study accession, or `NA_character_`.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' LinkedStudy("GSE168652")
#' }
linked_study <- function(accession, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)

  hit <- .first_xref_in(con, accession, .study_archives)
  if (!is.na(hit)) {
    return(hit)
  }

  meta <- tryCatch(project(accession, con = con), error = function(e) NULL)
  bioproject <- meta$bioproject
  if (length(bioproject) > 0 && !is.na(bioproject[1])) {
    return(bioproject[1])
  }
  NA_character_
}

#' Find the series that holds the processed files
#'
#' Resolves a sequencing study to its GEO or ArrayExpress series.
#'
#' @param accession A study accession (SRP, ERP, DRP, PRJ).
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   Cross-references are read from the REST API on either backend.
#'
#' @return The linked series accession, or `NA_character_`.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' LinkedGEO("SRP151530")
#' }
linked_geo <- function(accession, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)

  .first_xref_in(con, accession, .geo_archives)
}

#' The first cross-reference of `accession` held in one of `archives`, or `NA`
#' @noRd
.first_xref_in <- function(con, accession, archives) {
  hit <- .xrefs_in(con, accession, archives)
  if (length(hit)) hit[1] else NA_character_
}


#' Archives accepted by `convert_accessions(db = ...)`
#' @noRd
.convert_dbs <- c(
  "geo", "sra", "ena", "dra", "arrayexpress", "gsa", "gea", "bioproject"
)

#' Batch-resolve and cross-reference accessions across archives
#'
#' Posts accessions to `/convert` in batches of 200. Each row reports whether
#' the accession has a valid shape (`valid`), whether it exists in Seqout
#' (`exists`), its entity `kind`, `database`, parent `project`, linked
#' accessions grouped by archive (`related`), publication-inferred links
#' (`inferred`), and `targets` when `db` is supplied.
#'
#' Reads REST.
#'
#' @param accessions Character vector of accessions (GEO, SRA, ENA, DDBJ,
#'   ArrayExpress, GSA, GEA, BioProject, BioSample, or run IDs).
#' @param db Optional target archive: `"geo"`, `"sra"`, `"ena"`, `"dra"`,
#'   `"arrayexpress"`, `"gsa"`, `"gea"`, or `"bioproject"`. When given,
#'   `targets` holds the linked accessions in that archive.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble, one row per input accession. `input` holds the accession
#'   as it was given.
#'
#' @seealso [resolve_study()], [linked_study()], [linked_geo()].
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' ConvertAccessions(c("GSE168652", "SRR13927092"))
#' ConvertAccessions(c("GSE168652", "PRJNA713577"), db = "sra")
#' }
convert_accessions <- function(accessions, db = NULL, con = .con()) {
  .need_api(
    con, "convert_accessions",
    why = "Batch cross-archive conversion runs on the REST server."
  )
  rlang::check_required(accessions)
  items <- as.character(accessions)
  spec <- list(
    input = .pnt_chr,
    valid = .pnt_lgl,
    exists = .pnt_lgl,
    kind = .pnt_chr,
    database = .pnt_chr,
    project = .pnt_chr,
    related = function(x) list(x %||% list()),
    inferred = function(x) list(x %||% list()),
    targets = .pnt_list
  )
  if (length(items) == 0L) {
    return(.pnt_tibble(list(), spec))
  }
  if (!is.null(db)) {
    db <- tolower(trimws(as.character(db)[1]))
    if (!db %in% .convert_dbs) {
      known <- .convert_dbs
      cli::cli_abort(c(
        "{.arg db} must be one of {.val {known}}, not {.val {db}}."
      ))
    }
  }
  pages <- list()
  n <- length(items)
  starts <- seq.int(1L, n, by = .collection_page)
  for (s in starts) {
    chunk <- items[s:min(n, s + .collection_page - 1L)]
    body <- list(accessions = as.list(chunk))
    if (!is.null(db)) body$db <- db
    res <- .api_post(con, "/convert", body)
    pages[[length(pages) + 1L]] <- .as_record_list(res$results)
  }
  records <- unlist(pages, recursive = FALSE, use.names = FALSE) %||% list()
  .pnt_tibble(records, spec)
}
