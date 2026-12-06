#' Search every archive
#'
#' Searches GEO, SRA, ArrayExpress, ENA, GSA, DRA and GEA together.
#'
#' @param query Character. The text to search for. Optional with a filter.
#' @param ... Filters, by name: `db`, `source`, `organism`, `library_strategy`,
#'   `library_source`, `platform`, `instrument_model`, `multi_platform`,
#'   `country`, `journal`, `date_from`, `date_to`, `long_read`,
#'   `case_sensitive`, `assay_l1`, `assay_l2`, `published_after`,
#'   `published_before`, `pub_date_after`, `pub_date_before`, `sample_tissue`,
#'   `sample_disease`, `sample_cell_type`, `geo_country`, `geo_country_code`,
#'   `geo_country_code_iso2`, `geo_state`, `geo_district`, `geo_city`,
#'   `geo_postcode`, `geo_lat`, `geo_lng` and `geo_radius_km`. The Search
#'   article describes them.
#' @param sortby `"citations"`, `"journal"` or `"year"`. The default order is
#'   relevance.
#' @param order `"desc"`, the default, or `"asc"`.
#' @param limit Maximum rows. `NULL` returns every match in 200-row pages.
#' @param structured Read `query` as a boolean expression with exact terms.
#' @param expand Expand terms with ontology synonyms. `FALSE` uses exact terms.
#' @param exclude_ontology Character vector. The ontologies to keep out of the
#'   expansion, from `MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO` and
#'   `CVCL`. Shared ontology nodes remain while any source is kept.
#' @param single_cell Logical. `TRUE` keeps the studies flagged single-cell.
#' @param microbes `"found"` keeps studies whose reads show a virus or a
#'   bacterium. `"none"` keeps studies that were screened with no detection.
#'   Unscreened studies match neither. The filter makes one request per result
#'   and reads the first 200 results at most.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble of results, with a `took_ms` attribute.
#'
#' @seealso [sample_search()] when the answer must be samples, and the
#'   Search article for the filters and the costs.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' SeqoutSearch("liver cancer scRNA", limit = 10)
#' }
#'
#' \donttest{
#' # filters combine freely
#' SeqoutSearch("liver cancer", organism = "Homo sapiens", country = "Japan", limit = 10)
#'
#' # exact words
#' SeqoutSearch("spinal muscular atrophy", expand = FALSE, limit = 10)
#' }
#'
#' \donttest{
#' # force structured parsing
#' SeqoutSearch("liver cancer", structured = TRUE, limit = 10)
#'
#' # exclude ontology sources
#' SeqoutSearch("spinal muscular atrophy", exclude_ontology = c("MeSH", "CVCL"), limit = 10)
#'
#' # rank by citations
#' SeqoutSearch("liver cancer scRNA", db = "geo", sortby = "citations", limit = 10)
#' }
#'
#' \dontrun{
#' # slow broad scans on the server
#' SeqoutSearch('("aging" OR "aged") (gut OR colon) immun*', limit = 10)
#' SeqoutSearch(organism = "Mus musculus", assay_l1 = "Transcriptomic", limit = 10)
#'
#' # restrict to long-read (PacBio / Oxford Nanopore) studies
#' SeqoutSearch("liver fibrosis", long_read = TRUE, limit = 10)
#'
#' # single-cell studies whose reads were screened and show no microbe
#' SeqoutSearch("PBMC Rhapsody", single_cell = TRUE, microbes = "none", limit = 5)
#'
#' # exact case: LINE retrotransposons, not "cell line"
#' SeqoutSearch("LINE", case_sensitive = TRUE, limit = 10)
#' }
seqout_search <- function(query = NULL, ..., sortby = NULL, order = "desc",
                          limit = NULL, structured = FALSE, expand = TRUE,
                          exclude_ontology = NULL, single_cell = FALSE,
                          microbes = NULL, con = .con()) {
  .need_api(
    con, "seqout_search",
    why = "Use {.fn query} to write SQL over the dump."
  )
  order <- match.arg(order, c("desc", "asc"))
  if (!is.null(sortby)) {
    sortby <- match.arg(sortby, c("citations", "journal", "year"))
  }
  if (!is.logical(structured) || length(structured) != 1 || is.na(structured)) {
    cli::cli_abort("{.arg structured} must be {.code TRUE} or {.code FALSE}.")
  }
  if (!is.logical(expand) || length(expand) != 1 || is.na(expand)) {
    cli::cli_abort("{.arg expand} must be {.code TRUE} or {.code FALSE}.")
  }
  exclude_ontology <- .check_ontologies(exclude_ontology)
  if (!isTRUE(single_cell) && !isFALSE(single_cell)) {
    cli::cli_abort("{.arg single_cell} must be {.code TRUE} or {.code FALSE}.")
  }
  if (!is.null(microbes)) microbes <- match.arg(microbes, c("found", "none"))

  filters <- .compact(list(...))
  .check_filter_names(filters)
  .check_iso_dates(filters)
  if (is.null(query) && length(filters) == 0) {
    cli::cli_abort("Give {.arg query}, at least one filter, or both.")
  }

  narrowed <- any(names(filters) %in% .structured_only)
  .check_boolean_reachable(query, structured, filters, narrowed)
  if (narrowed && length(exclude_ontology)) {
    cli::cli_abort(c(
      "{.arg exclude_ontology} cannot be combined with
       {.arg {intersect(names(filters), .structured_only)}}.",
      i = "That search does not expand terms, so there is nothing to switch off."
    ))
  }
  # structured endpoint ignores dates and sort. Apply them on returned columns
  local <- list()
  if (narrowed) {
    .reject_filters(filters, setdiff(.fulltext_only, .local_filters))
    local <- filters[intersect(names(filters), .local_filters)]
    filters <- filters[setdiff(names(filters), .local_filters)]
  }
  # db and source name the same field on different endpoints
  if (narrowed && !is.null(filters$db)) {
    filters$source <- filters$db
    filters$db <- NULL
  }
  if (!narrowed && !is.null(filters$source)) {
    filters$db <- filters$source
    filters$source <- NULL
  }

  local_sort <- narrowed && !is.null(sortby)
  # local filtering or sorting makes limit count after all pages
  walk_all <- length(local) > 0 || local_sort || single_cell

  out <- .paginate_api(
    con,
    if (narrowed) "/search/structured" else "/search",
    .compact(c(
      list(q = query),
      # structured=true means exact terms and disables expansion
      # exclude_ontology is comma-joined to match the server and website
      if (!narrowed && (structured || !expand)) list(structured = "true"),
      if (length(exclude_ontology)) {
        list(exclude_ontology = paste(exclude_ontology, collapse = ","))
      },
      if (!local_sort) list(sortby = sortby, order = order),
      filters
    )),
    max_pages = if (walk_all) {
      Inf
    } else if (!is.null(microbes)) {
      # the microbe scan reads no more rows than this
      ceiling(.microbe_scan / .collection_page)
    } else if (is.null(limit)) {
      Inf
    } else {
      ceiling(limit / .collection_page)
    }
  )
  out <- .apply_local_filters(out, local)
  if (local_sort) {
    out <- .sort_results(out, sortby, order)
  }
  if (single_cell && nrow(out) > 0) {
    out <- .keep_rows(out, out$is_single_cell %in% TRUE)
  }
  if (!is.null(microbes)) {
    out <- .keep_by_microbes(out, microbes, limit, con)
  }
  if (!is.null(limit) && nrow(out) > limit) {
    keep <- attributes(out)[c("total", "took_ms")]
    out <- out[seq_len(limit), , drop = FALSE]
    attributes(out)[names(keep)] <- keep
  }
  out
}

#' Search with one English sentence
#'
#' The server turns a sentence such as `"human PBMC 10x from 2023"` into a
#' query and filters, then searches. What it cannot place comes back as a
#' warning. One page only: use [seqout_search()] with explicit filters to walk
#' further.
#'
#' Reads REST. The parser runs on the server.
#'
#' @param query One sentence.
#' @param limit Rows to return, at most 200.
#' @param source Optional archive filter (`"geo"`, `"sra"`, `"ena"`, `"dra"`,
#'   `"arrayexpress"`, `"gsa"`, `"gea"`).
#' @param dry_run Logical. When `TRUE`, parse the sentence and do not execute
#'   the search. Returns an empty tibble whose `parsed` attribute shows the
#'   extracted query, filters, and warnings.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble with the columns of [seqout_search()]. The attribute
#'   `parsed` holds how the server read the sentence (`q`, `filters`,
#'   `matched`, `excluded`, `warnings`). `total` holds the number of matches.
#'
#' @seealso [seqout_search()] for explicit filters.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' hits <- SeqoutSearchNL("human PBMC 10x from 2023", limit = 5)
#' attr(hits, "parsed")$filters
#' }
seqout_search_nl <- function(query, limit = 50, source = NULL, dry_run = FALSE,
                             con = .con()) {
  .need_api(
    con, "seqout_search_nl",
    why = "The parser that reads the sentence runs on the server."
  )
  .check_query(query)
  if (!rlang::is_bool(dry_run)) {
    cli::cli_abort("{.arg dry_run} must be {.code TRUE} or {.code FALSE}.")
  }
  lim <- min(max(1L, as.integer(limit)), .collection_page)
  params <- .compact(list(
    q = query,
    limit = lim,
    source = source,
    dry_run = if (dry_run) TRUE
  ))
  res <- do.call(.api_get, c(list(con = con, path = "/search/nl"), params))
  warnings <- unlist(res$parsed$warnings)
  for (w in warnings) {
    cli::cli_warn("{w}")
  }
  excluded <- unlist(res$parsed$excluded)
  if (length(excluded) > 0L && !any(grepl("exclud", warnings, ignore.case = TRUE))) {
    cli::cli_warn(c(
      "Natural-language exclusions ({.val {excluded}}) are parsed for inspection only.",
      i = "Use {.fn seqout_search} with {.code NOT} or filter locally to exclude them."
    ))
  }
  out <- .records_to_tibble(res$results)
  attr(out, "total") <- res$total
  attr(out, "took_ms") <- res$took_ms
  attr(out, "parsed") <- res$parsed
  out
}

#' Both endpoints need one non-empty query to rank against
#' @noRd
.check_query <- function(query) {
  if (!rlang::is_string(query) || !nzchar(trimws(query))) {
    cli::cli_abort("{.arg query} must be one non-empty string.")
  }
  invisible(NULL)
}

#' Release date column used for local date filtering and year sorting
#'
#' Matches the server: prefer `published_at`, then fall back to `updated_at`.
#' @noRd
.result_release_date <- function(out) {
  pub <- if ("published_at" %in% names(out)) as.character(out$published_at) else rep(NA_character_, nrow(out))
  upd <- if ("updated_at" %in% names(out)) as.character(out$updated_at) else rep(NA_character_, nrow(out))
  use_upd <- is.na(pub) | !nzchar(trimws(pub))
  pub[use_upd] <- upd[use_upd]
  pub
}

#' Apply the day bounds in R, on the column the server uses
#'
#' The full-text endpoint bounds release dates (`published_at`, with fallback
#' to `updated_at`).
#' @noRd
.apply_local_filters <- function(out, local) {
  if (length(local) == 0 || nrow(out) == 0) {
    return(out)
  }
  if (!any(c("published_at", "updated_at") %in% names(out))) {
    cli::cli_warn(
      "No {.field published_at} or {.field updated_at} column came back; {.arg {names(local)}} not applied."
    )
    return(out)
  }
  seen <- as.Date(substr(.result_release_date(out), 1, 10))
  keep <- !is.na(seen)
  if (!is.null(local$date_from)) keep <- keep & seen >= as.Date(local$date_from)
  if (!is.null(local$date_to)) keep <- keep & seen <= as.Date(local$date_to)
  .keep_rows(out, keep)
}

#' Sort locally for structured search
#' @noRd
.sort_results <- function(out, sortby, order) {
  if (nrow(out) == 0) {
    return(out)
  }
  if (identical(sortby, "year")) {
    if (!any(c("published_at", "updated_at") %in% names(out))) {
      return(out)
    }
    v <- .result_release_date(out)
    value <- ifelse(is.na(v), "", v)
    return(.keep_rows(out, order(value, decreasing = identical(order, "desc"))))
  }
  column <- c(citations = "citation_count", journal = "journal")[[sortby]]
  if (!column %in% names(out)) {
    return(out)
  }
  value <- out[[column]]
  value <- if (identical(sortby, "citations")) {
    v <- suppressWarnings(as.numeric(value))
    ifelse(is.na(v), 0, v)
  } else {
    v <- as.character(value)
    ifelse(is.na(v), "", v)
  }
  .keep_rows(out, order(value, decreasing = identical(order, "desc")))
}

#' "found" or "none" for a study whose reads were screened
#'
#' NA means not screened, which rules nothing out.
#' @noRd
.microbe_state <- function(accession, con) {
  s <- project_single_cell_summary(accession, con = con)
  if (nrow(s) == 0 || !isTRUE(s$microbe_measured)) {
    return(NA_character_)
  }
  hits <- sum(s$n_viral_organisms, s$n_bacterial_organisms, na.rm = TRUE)
  if (hits > 0) "found" else "none"
}

# every study needs one lookup
.microbe_scan <- 200L

#' Keep the studies in the wanted screening state
#'
#' Stops at limit matches, so a small limit makes few requests.
#' @noRd
.keep_by_microbes <- function(out, want, limit, con) {
  keep <- logical(nrow(out))
  enough <- limit %||% Inf
  for (i in seq_len(min(nrow(out), .microbe_scan))) {
    keep[i] <- identical(.microbe_state(out$accession[i], con), want)
    if (sum(keep) >= enough) break
  }
  total <- attr(out, "total")
  more <- nrow(out) > .microbe_scan ||
    (nrow(out) >= .microbe_scan && (is.null(total) || is.na(total) || total > .microbe_scan))
  if (more && sum(keep) < enough) {
    cli::cli_warn(c(
      "Stopped after {(.microbe_scan)} results.",
      i = "Narrow the query to check the rest."
    ))
  }
  .keep_rows(out, keep)
}

#' Subset rows and keep the attributes the caller reads
#' @noRd
.keep_rows <- function(out, i) {
  keep <- attributes(out)[c("total", "took_ms")]
  out <- out[i, , drop = FALSE]
  attributes(out)[names(keep)] <- keep
  out
}

#' Filters both endpoints accept
#'
#' Shared names match the website sidebar and keep `country` as study country.
#' @noRd
.shared_filters <- c(
  "organism", "library_strategy", "platform", "country", "journal",
  "instrument_model", "multi_platform"
)

#' Filters only the full-text `/search` accepts
#'
#' `db` is translated to structured `source`. `long_read` restricts to
#' studies with a PacBio or Oxford Nanopore experiment, any archive.
#' `case_sensitive` keeps matches whose title or summary has the query words in
#' the exact case.
#' @noRd
.fulltext_only <- c(
  "library_source", "date_from", "date_to", "long_read", "case_sensitive"
)

#' Full-text filters applied locally for structured search
#'
#' `date_from` and `date_to` bound the returned release date: `published_at`,
#' or `updated_at` when `published_at` is missing.
#' @noRd
.local_filters <- c("date_from", "date_to")

#' Filters only `/search/structured` accepts
#'
#' Date and centre filters stay local because endpoint semantics differ.
#' @noRd
.structured_only <- c(
  "assay_l1", "assay_l2",
  "geo_country", "geo_country_code", "geo_country_code_iso2",
  "geo_city", "geo_state", "geo_district", "geo_postcode",
  "geo_lat", "geo_lng", "geo_radius_km",
  "published_after", "published_before",
  "pub_date_after", "pub_date_before",
  "sample_tissue", "sample_disease", "sample_cell_type"
)

#' Filters the server validates as `yyyy-mm-dd`
#'
#' The server answers 422 for a day it cannot parse, so the shape is checked
#' here first.
#' @noRd
.date_filters <- c(
  "date_from", "date_to",
  "published_after", "published_before",
  "pub_date_after", "pub_date_before"
)

#' Every name `...` can carry
#' @noRd
.search_filters <- sort(c(
  .shared_filters, .fulltext_only, .structured_only, "db", "source"
))

#' The ontologies the search expands with
#'
#' The server ignores unknown ontology names, so reject them here.
#' @noRd
.ontologies <- c(
  "MONDO", "MeSH", "HGNC", "CHEBI", "UBERON", "CL", "EFO", "CVCL"
)

#' Normalise ontology names and reject unknown values
#' @noRd
.check_ontologies <- function(x) {
  if (is.null(x) || length(x) == 0) {
    return(NULL)
  }
  if (!is.character(x)) {
    cli::cli_abort("{.arg exclude_ontology} must be a character vector.")
  }
  x <- trimws(x)
  hit <- match(tolower(x), tolower(.ontologies))
  bad <- x[is.na(hit)]
  if (length(bad)) {
    # copy to a plain name so cli does not parse .ontologies as a style
    known <- .ontologies
    cli::cli_abort(c(
      "{.val {bad}} {?is/are} not an ontology this search expands with.",
      i = "Available: {.val {known}}."
    ))
  }
  unique(.ontologies[hit])
}

#' Refuse a filter name no endpoint has, and guess what was meant
#'
#' `noun` names the allowed set. `help` replaces long lists.
#' @noRd
.check_filter_names <- function(filters, allowed = .search_filters,
                                noun = "search filter", help = NULL) {
  if (!length(filters)) {
    return(invisible(NULL))
  }
  nms <- names(filters)
  if (is.null(nms) || any(!nzchar(nms))) {
    cli::cli_abort("Every filter in {.arg ...} must be named.")
  }
  bad <- setdiff(nms, allowed)
  if (!length(bad)) {
    return(invisible(NULL))
  }
  near <- allowed[colSums(utils::adist(bad, allowed, ignore.case = TRUE) <= 2) > 0]
  cli::cli_abort(c(
    "{.arg {bad}} {?is/are} not a {noun}.",
    i = if (length(near)) "Did you mean {.arg {near}}?",
    i = help %||% "Available: {.arg {allowed}}."
  ))
}

#' @noRd
.check_iso_dates <- function(filters) {
  given <- intersect(names(filters), .date_filters)
  bad <- given[!vapply(
    filters[given],
    function(v) is.character(v) && grepl("^\\d{4}-\\d{2}-\\d{2}$", v),
    logical(1)
  )]
  if (length(bad) == 0) {
    return(invisible(NULL))
  }
  cli::cli_abort(c(
    "{.arg {bad}} must be an ISO date string, {.val yyyy-mm-dd}.",
    i = "Got {.val {unlist(filters[bad])}}.",
    i = "A {.cls Date} works too: {.code format(as.Date(x))}."
  ))
}

#' Does this query read as a boolean expression?
#'
#' Mirrors the server trigger: grouping, quotes, wildcard, or uppercase boolean op.
#' @noRd
.is_boolean_query <- function(q) {
  !is.null(q) && grepl('[()"*]|\\b(OR|AND|NOT)\\b', q)
}

#' Refuse to flatten a boolean query into a bag of words
#'
#' Structured search reads boolean syntax as prose. R cannot repair that.
#' @noRd
.check_boolean_reachable <- function(query, structured, filters, narrowed) {
  if (!narrowed || !(structured || .is_boolean_query(query))) {
    return(invisible(NULL))
  }
  with <- intersect(names(filters), .structured_only)
  cli::cli_abort(c(
    "A boolean {.arg query} cannot be combined with {.arg {with}}.",
    "i" = "Only the full-text search reads {.code ()}, {.code \"\"}, {.code *}
           and {.code OR}/{.code AND}/{.code NOT}; the other one would read
           them as words.",
    "i" = "Drop {.arg {with}}, or write {.arg query} as plain text."
  ))
}

#' The one pair of filters no search can answer at the same time
#' @noRd
.reject_filters <- function(filters, unsupported) {
  bad <- intersect(names(filters), unsupported)
  if (length(bad) == 0) {
    return(invisible(NULL))
  }
  with <- intersect(names(filters), .structured_only)
  cli::cli_abort(c(
    "{.arg {bad}} cannot be combined with {.arg {with}}.",
    i = "No search answers both. Drop {cli::qty(length(bad))}{?it/them},
         or drop {.arg {with}}."
  ))
}


#' Count the matches of a search
#'
#' Groups the full [seqout_search()] match set by facet.
#'
#' Values order by `score`, the summed match rank. `score` is 0 without a query.
#'
#' @param query Character. The text to count the matches of. Required.
#' @param ... Filters, by name, to count *within*: `db`, `organism`, `country`,
#'   `library_strategy`, `library_source`, `instrument_model`, `platform`,
#'   `journal`, `multi_platform`, `year_from`, `year_to` and `case_sensitive`.
#' @param structured Read `query` as a boolean expression, as [seqout_search()].
#' @param exclude_ontology Ontologies to keep out of the query expansion. See
#'   [seqout_search()].
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble of `facet`, `value`, `count` and `score`, with `total` and
#'   `max_rank` attributes.
#'
#' @seealso [seqout_search()] for the results themselves, [search_suggest()]
#'   when a query returns nothing.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' f <- SearchFacets("liver cancer")
#' attr(f, "total")
#'
#' # organism facet
#' f[f$facet == "organism", ]
#'
#' # count within a narrower set
#' SearchFacets("liver cancer", organism = "Homo sapiens")
#' }
search_facets <- function(query, ..., structured = FALSE,
                          exclude_ontology = NULL, con = .con()) {
  .need_api(
    con, "search_facets",
    why = "Use {.fn query} to group over the dump with SQL."
  )
  rlang::check_required(query)
  .check_query(query)
  if (!rlang::is_bool(structured)) {
    cli::cli_abort("{.arg structured} must be {.code TRUE} or {.code FALSE}.")
  }
  exclude_ontology <- .check_ontologies(exclude_ontology)

  filters <- .compact(list(...))
  .check_filter_names(filters, .facet_filters, "facet filter")

  res <- do.call(.api_get, c(
    list(con = con, path = "/search/facets", q = query),
    if (structured) list(structured = "true"),
    if (length(exclude_ontology)) list(exclude_ontology = exclude_ontology),
    filters
  ))

  out <- .facets_to_tibble(res$facets)
  attr(out, "total") <- res$total
  attr(out, "max_rank") <- res$max_rank
  out
}

#' One row per facet value
#' @noRd
.facets_to_tibble <- function(facets) {
  .pnt_tibble(
    .labelled(facets, "facet"),
    list(
      facet = .pnt_chr, value = .pnt_chr,
      count = .pnt_num, score = .pnt_num
    )
  )
}

#' The sidebar's own filter set
#'
#' Excludes `assay_*` and `geo_*` because the endpoint ignores them.
#' @noRd
.facet_filters <- sort(c(
  .shared_filters, "db", "library_source", "year_from", "year_to",
  "case_sensitive"
))


#' Suggest spelling corrections for a query
#'
#' Asks the server for a corrected spelling of `query`. The result has a
#' `corrected_query` column and a `corrections` list column.
#'
#' @param query Character. The query as it was typed.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble of suggestions, empty when the query needs no correction.
#'
#' @seealso [seqout_search()], and [search_facets()] for a query that matched
#'   too much.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' SearchSuggest("livre cancr")
#'
#' # already spelled correctly
#' SearchSuggest("liver cancer")
#' }
search_suggest <- function(query, con = .con()) {
  .need_api(con, "search_suggest")
  rlang::check_required(query)
  .check_query(query)
  res <- .api_get(con, "/search/suggest", q = query)
  suggestions <- res$suggestions
  # empty typed tibble keeps the corrected_query column
  if (length(suggestions) == 0) {
    return(tibble::tibble(corrected_query = character(0), corrections = list()))
  }
  .records_to_tibble(suggestions)
}


#' Filters `/search/investigators` accepts
#' @noRd
.investigator_filters <- c(
  "organism", "library_strategy", "library_source", "instrument_model",
  "platform", "journal", "year_from", "year_to"
)

#' @noRd
.search_dbs <- setdiff(.convert_dbs, "bioproject")

#' Rank investigators who publish studies on a topic
#'
#' Ranks senior (last) authors or all authors across studies that match
#' `query`, joined through linked PubMed publications.
#'
#' Reads REST.
#'
#' @param query Character. Search text (supports the same boolean syntax as
#'   [seqout_search()]).
#' @param ... Optional search filters: `organism`, `library_strategy`,
#'   `library_source`, `instrument_model`, `platform`, `journal`, `year_from`,
#'   `year_to`.
#' @param db Optional archive filter (`"geo"`, `"sra"`, `"ena"`, `"dra"`,
#'   `"arrayexpress"`, `"gsa"`, `"gea"`).
#' @param structured Logical. Parse `query` as an exact boolean expression.
#' @param country Optional normalised country name filter (e.g. `"India"`).
#' @param senior_only Logical. When `TRUE` (default), count only senior (last)
#'   authors. `FALSE` counts all authors.
#' @param limit Maximum investigators to return, 1 to 200.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A tibble with `name`, `n_projects`, `n_papers` and `center_name`,
#'   with `matched_projects`, `scoped_projects`, `covered_projects`,
#'   `senior_only` and `total` attributes.
#'
#' @seealso [author()] to list projects by one author name, [seqout_search()].
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' SearchInvestigators("spatial transcriptomics", limit = 10)
#' }
search_investigators <- function(query, ..., db = NULL, structured = FALSE,
                                 country = NULL, senior_only = TRUE,
                                 limit = 20, con = .con()) {
  .need_api(
    con, "search_investigators",
    why = "Investigator ranking runs over the server's search and PubMed index."
  )
  rlang::check_required(query)
  .check_query(query)
  if (!is.null(db)) {
    db <- tolower(trimws(as.character(db)))
    if (length(db) != 1L || is.na(db) || !(db %in% .search_dbs)) {
      cli::cli_abort("{.arg db} must be one of {.val {(.search_dbs)}}, not {.val {db}}.")
    }
  }
  if (!rlang::is_bool(structured)) {
    cli::cli_abort("{.arg structured} must be {.code TRUE} or {.code FALSE}.")
  }
  if (!rlang::is_bool(senior_only)) {
    cli::cli_abort("{.arg senior_only} must be {.code TRUE} or {.code FALSE}.")
  }
  lim <- .cap(limit, max = .collection_page)
  filters <- .compact(list(...))
  .check_filter_names(filters, .investigator_filters, "investigator filter")

  params <- .compact(c(
    list(
      q = query,
      db = db,
      structured = if (structured) TRUE,
      country = country,
      senior_only = senior_only,
      limit = lim
    ),
    filters
  ))
  res <- do.call(.api_get, c(list(con = con, path = "/search/investigators"), params))
  out <- .pnt_tibble(
    .as_record_list(res$investigators),
    list(
      name = .pnt_chr,
      n_projects = .pnt_int,
      n_papers = .pnt_int,
      center_name = .pnt_chr
    )
  )
  attr(out, "matched_projects") <- res$matched_projects
  attr(out, "scoped_projects") <- res$scoped_projects
  attr(out, "covered_projects") <- res$covered_projects
  attr(out, "senior_only") <- res$senior_only
  attr(out, "total") <- res$total
  out
}
