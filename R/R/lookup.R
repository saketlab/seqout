#' Find projects linked to a publication
#'
#' Looks up one publication by PubMed ID or DOI and returns the projects
#' linked to it.
#'
#' @param id Bare PubMed ID (digits) or DOI that starts `10.`. URLs error.
#'   Give `id`, or `pmid`/`doi`, not both.
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   The REST API is read on either backend.
#' @param pmid PubMed ID.
#' @param doi DOI.
#'
#' @return A tibble of linked projects, empty when the publication is unknown.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' Paper("34764296")
#' Paper(doi = "10.1038/s41467-021-26864-x")
#' }
paper <- function(id = NULL, pmid = NULL, doi = NULL, con = .con()) {
  .check_connection(con)
  if (!is.null(id)) {
    if (!is.null(pmid) || !is.null(doi)) {
      cli::cli_abort("Give {.arg id} or {.arg pmid}/{.arg doi}, not both.")
    }
    if (length(id) != 1L || is.na(id) || !(is.character(id) || is.numeric(id))) {
      cli::cli_abort("{.arg id} must be one PubMed ID or DOI.")
    }
    id <- trimws(as.character(id))
    # bare PubMed IDs are digits. Bare DOIs start 10.
    if (grepl("^10\\.", id)) {
      doi <- id
    } else if (grepl("^[0-9]+$", id)) {
      pmid <- id
    } else {
      cli::cli_abort(c(
        "{.arg id} is neither a PubMed ID nor a DOI.",
        i = "A PubMed ID is digits; a DOI starts with {.val 10.}.",
        i = "Pass {.arg pmid} or {.arg doi} to say which it is."
      ))
    }
  }
  if (is.null(pmid) && is.null(doi)) {
    cli::cli_abort("Give {.arg id}, {.arg pmid} or {.arg doi}.")
  }
  res <- .api_get(con, "/publication", pmid = pmid, doi = doi, null_on = 404L)
  .records_to_tibble(.as_record_list(res$projects %||% res))
}


#' Datasets linked to an author
#'
#' Datasets named by an author's publications.
#'
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   The REST API is read on either backend.
#' @param name The author name as it appears in the publication record.
#' @param limit Maximum datasets to return.
#'
#' @return A tibble of projects.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' Author("Aviv Regev")
#' }
author <- function(name, limit = 200, con = .con()) {
  .check_connection(con)
  rlang::check_required(name)
  res <- .api_get(con, "/author/projects", q = name, limit = limit)
  .records_to_tibble(.as_record_list(res))
}


#' BibTeX for the papers behind a dataset
#'
#' Assembles entries from the dataset publication record.
#' `type = "all"` includes reanalysis papers.
#'
#' A dataset with no linked paper returns `character(0)`.
#'
#' Reads REST. The dump lacks reanalysis papers and often publication dates.
#'
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#' @param accession A project accession, or several. Several return one
#'   bibliography, each entry named for the dataset it came from.
#' @param type `"original"`, the default, or `"all"`.
#'
#' @return A character string of BibTeX entries, or `character(0)`. Several
#'   accessions return a character vector named by dataset.
#'
#' @seealso `seqout_get(x)$pubs` for the same papers as a tibble, and [paper()]
#'   to go the other way, from a paper to the datasets.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' cat(Citations("GSE151530"))
#'
#' # include reanalysis papers
#' cat(Citations("GSE168652", type = "all"))
#'
#' writeLines(Citations("GSE151530"), file.path(tempdir(), "GSE151530.bib"))
#' }
citations <- function(accession, type = "original", con = .con()) {
  .need_api(
    con, "citations",
    why = "The dump has no reanalysis papers and often no publication date."
  )
  rlang::check_required(accession)
  type <- match.arg(type, c("original", "all"))
  if (length(accession) == 1L) {
    return(project_citations(accession, type = type, format = "bibtex", con = con))
  }
  # one bibliography over several datasets, each entry named for its source
  each <- lapply(accession, function(a) {
    project_citations(a, type = type, format = "bibtex", con = con)
  })
  stats::setNames(unlist(each, use.names = FALSE), rep(accession, lengths(each)))
}


#' Short project records for many accessions
#'
#' Batches project lookup.
#'
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   A Parquet connection reads the dump and returns only `accession`, `title`
#'   and `description`.
#' @param accessions A character vector of project accessions.
#'
#' @return A tibble, one row per project.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' Summaries(c("GSE168652", "GSE100379"))
#' }
summaries <- function(accessions, con = .con()) {
  .check_connection(con)
  rlang::check_required(accessions)

  # a BioProject has no record of its own. Names keep the asked-for accession
  resolved <- vapply(accessions, function(a) .prj_study(con, a), character(1))

  out <- if (identical(con$backend, "parquet")) {
    .summaries_from_db(con, unname(resolved))
  } else {
    res <- .api_post(
      con, "/bulk/project-metadata",
      list(accessions = as.list(unname(resolved)))
    )
    # NULL means no answer, not no records
    if (is.null(res)) {
      return(.records_to_tibble(list()))
    }
    .records_to_tibble(.as_record_list(res))
  }

  # a row can go missing with no error, which misaligns a bind beside the input
  missing <- names(resolved)[!resolved %in% out$accession]
  if (length(missing) > 0) {
    cli::cli_warn(c(
      "{length(missing)} of {length(resolved)} accession{?s}
       {cli::qty(length(missing))}{?has/have} no project record.",
      i = "Missing: {.val {missing}}",
      i = "A sample, experiment or run accession has none; ask for its study."
    ))
  }
  out
}

#' The same short records, read from the dump
#'
#' Group accessions by table. The dump lacks the organism column.
#' @noRd
.summaries_from_db <- function(con, accessions) {
  # a run or sample has no project table; the caller reports it missing
  tables <- vapply(accessions, function(a) {
    .accession_row(a)$table %||% NA_character_
  }, character(1))
  groups <- split(accessions[!is.na(tables)], tables[!is.na(tables)])
  frames <- lapply(names(groups), function(tbl) {
    accs <- groups[[tbl]]
    m <- .table_column_map(tbl)
    sql <- sprintf(
      "SELECT %s AS accession, %s AS title, %s AS description FROM %s WHERE %s IN (%s)",
      m$acc_col, m$title_col, m$desc_col, tbl, m$acc_col,
      paste(rep("?", length(accs)), collapse = ", ")
    )
    .db_query(con, sql, params = as.list(accs))
  })
  frames <- Filter(function(df) nrow(df) > 0, frames)
  if (length(frames) == 0) {
    return(tibble::tibble(accession = character(0)))
  }
  tibble::as_tibble(do.call(rbind, frames))
}


#' Studies closest to a project in embedding space
#'
#' Returns precomputed nearest neighbours for a GEO series (`GSE*`) or
#' SRA-family study (`SRP*`, `ERP*`, `DRP*`), ordered by embedding distance.
#' Returns an empty tibble when the study has no precomputed neighbours.
#'
#' Reads REST.
#'
#' @param accession A GEO series or SRA-family study accession.
#' @param limit Maximum similar studies to return, 1 to 100.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble with `accession`, `distance`, `title`, `organisms`
#'   (list column) and `source`, with an `accession` attribute that names the
#'   seed study.
#'
#' @seealso [seqout_get()] (`d$similar`), [seqout_search()].
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' ProjectSimilar("GSE168652", limit = 5)
#' }
project_similar <- function(accession, limit = 10, con = .con()) {
  .need_api(
    con, "project_similar",
    why = "Nearest-neighbour embeddings are served only by the REST API."
  )
  rlang::check_required(accession)
  acc <- toupper(trimws(accession))
  lim <- .cap(limit, max = 100L)
  res <- .api_get(
    con, paste0("/project/", acc, "/similar"),
    limit = lim, null_on = 404L
  )
  spec <- list(
    accession = .pnt_chr,
    distance = .pnt_num,
    title = .pnt_chr,
    organisms = .pnt_list,
    source = .pnt_chr
  )
  rows <- if (is.null(res)) list() else .as_record_list(res$similar)
  out <- .pnt_tibble(rows, spec)
  attr(out, "accession") <- acc
  out
}


#' Latest indexed release timestamps per archive
#'
#' Reports when each archive was last indexed by Seqout, along with the overall
#' latest timestamp and backend version.
#'
#' Reads REST.
#'
#' @param db Optional archive name (`"geo"`, `"sra"`, `"ena"`, `"arrayexpress"`,
#'   `"gsa"`, `"dra"`, `"gea"`) to query one archive, or `NULL` (default) for
#'   every archive.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble with `source` and `last_updated`, with `last_updated`
#'   (overall timestamp) and `server_version` attributes.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' LastUpdated()
#' }
last_updated <- function(db = NULL, con = .con()) {
  .need_api(
    con, "last_updated",
    why = "Index freshness timestamps are served only by the REST API."
  )
  params <- if (!is.null(db)) list(db = tolower(trimws(db))) else list()
  res <- do.call(.api_get, c(list(con = con, path = "/stats/last-updated"), params))
  by_source <- res$by_source
  if (is.null(by_source) && !is.null(res$db)) {
    by_source <- stats::setNames(list(res$last_updated), res$db)
  }
  by_source <- by_source %||% list()
  srcs <- names(by_source) %||% character(0)
  ts <- vapply(by_source, .pnt_chr, character(1), USE.NAMES = FALSE)
  out <- tibble::tibble(source = srcs, last_updated = ts)
  attr(out, "last_updated") <- .pnt_chr(res$last_updated)
  attr(out, "server_version") <- .pnt_chr(res$server_version)
  out
}
