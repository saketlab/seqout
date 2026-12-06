#' One term, its synonyms and its children, as a tibble
#'
#' `xrefs` is a list column because a term can carry several source IDs.
#' @noRd
.onto_tibble <- function(rows) {
  tibble::tibble(
    relation = vapply(rows, function(r) r$relation, character(1)),
    name = vapply(rows, function(r) .pnt_chr(r$name), character(1)),
    xrefs = lapply(rows, function(r) as.character(unlist(r$xrefs, use.names = FALSE))),
    has_children = vapply(rows, function(r) .pnt_lgl(r$has_children), logical(1))
  )
}

#' A term row, in the shape `.onto_tibble()` reads.
#' @noRd
.onto_row <- function(record, relation) {
  list(
    relation = relation,
    name = record$name,
    xrefs = record$xrefs,
    has_children = record$has_children %||% FALSE
  )
}


#' What the ontology graph knows about a term
#'
#' Looks up one term in the graph used for search expansion.
#' Returns source IDs, synonyms and direct children.
#'
#' `max_hops` bounds the walk over the synonym links only. Children are always
#' the direct children of the resulting synonym cluster, at any `max_hops`.
#'
#' A term absent from the graph returns an empty tibble.
#'
#' Reads REST. The ontology graph is absent from the dump.
#'
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#' @param term The word or phrase to look up. Case does not matter.
#' @param max_hops How far to walk the synonym links, 1 to 4.
#' @param children Set `FALSE` to skip the children, which is much cheaper.
#'
#' @return A tibble with one row for the term, one for each synonym and one for
#'   each child. Columns: `relation`, `name`, `xrefs` (a list column of source
#'   CURIEs) and `has_children`. The `synonym_total`, `children_truncated` and
#'   `max_hops` attributes report what the server capped.
#'
#' @seealso [seqout_search()], which expands a plain query through this graph.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' Ontology("liver")
#'
#' # The identifiers alone, without the hierarchy query
#' Ontology("breast cancer", children = FALSE)$xrefs
#'
#' # Terms one level down that expand further
#' onto <- Ontology("liver")
#' onto[onto$relation == "child" & onto$has_children, "name"]
#' }
ontology <- function(term, max_hops = 2, children = TRUE, con = .con()) {
  .need_api(
    con, "ontology",
    why = "The ontology graph is a separate database and is not in the dump."
  )
  check_required(term)

  res <- .api_get(
    con, "/ontology/term",
    term = term,
    max_hops = max_hops,
    # httr2 writes a logical as TRUE/FALSE. The API reads the JSON spelling.
    children = tolower(as.character(isTRUE(children))),
    null_on = 404L
  )
  if (is.null(res)) {
    return(.onto_tibble(list()))
  }

  rows <- c(
    list(.onto_row(res, "term")),
    lapply(.as_record_list(res$synonyms), .onto_row, relation = "synonym"),
    lapply(.as_record_list(res$children), .onto_row, relation = "child")
  )
  out <- .onto_tibble(rows)
  # The server caps synonyms at 500 and children at 300, so say what was cut.
  attr(out, "synonym_total") <- .pnt_int(res$synonym_total)
  attr(out, "children_truncated") <- isTRUE(res$children_truncated)
  attr(out, "max_hops") <- .pnt_int(res$max_hops)
  out
}

#' The identifiers of a term and of the terms below it
#'
#' Walks the hierarchy down from `term` and makes one request for each term
#' that has children.
#'
#' Reads REST. The ontology graph is absent from the dump.
#'
#' @param term The name of the term to start from.
#' @param depth How many levels to walk down.
#' @param ontology Keep the identifiers of one source, for example `"CL"`. A
#'   child with no identifier from it is not followed.
#' @param con A REST `seqout_connection`. Defaults to the shared REST connection.
#'
#' @return A character vector of CURIEs.
#'
#' @seealso [ontology()], which gives the direct children of a term.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' OntologyDescendants("plasma cell", depth = 1, ontology = "CL")
#' }
ontology_descendants <- function(term, depth = 4, ontology = NULL, con = .con()) {
  if (!is.null(ontology)) {
    ontology <- .onto_source(ontology)
  }
  top <- ontology(term, max_hops = 1, con = con)
  ids <- unlist(top$xrefs[top$relation == "term"])
  seen <- term
  kids <- top[top$relation == "child", ]
  for (d in seq_len(depth)) {
    own <- vapply(kids$xrefs, function(x) length(.onto_ids_in(x, ontology)) > 0L, logical(1))
    kids <- kids[!kids$name %in% seen & own, ]
    ids <- c(ids, unlist(kids$xrefs))
    seen <- c(seen, kids$name)
    parents <- unique(kids$name[kids$has_children])
    if (!length(parents) || d == depth) break
    kids <- do.call(rbind, lapply(parents, function(name) {
      below <- ontology(name, max_hops = 1, con = con)
      below[below$relation == "child", ]
    }))
  }
  unique(.onto_ids_in(ids, ontology))
}

#' Map a column of labels to ontology identifiers
#'
#' Adds `<column>_ontology_id` columns with comma-separated CURIEs.
#' Missing or empty labels become `NA`.
#'
#' Only the identifiers of the label itself are read. Under `use_synonyms`,
#' synonym IDs can be narrower. Own IDs win.
#'
#' Reads REST. The ontology graph is absent from the dump.
#'
#' @param x A data frame to copy and annotate.
#' @param columns Character. The name of one column, or of several.
#' @param ontology Keep the identifiers of one source only, for example `"CL"`
#'   for cell types or `"UBERON"` for anatomy. The default keeps all of them.
#' @param use_synonyms Let a label with no identifier of its own take the
#'   identifiers of its synonyms. `FALSE` by default.
#' @param max_hops How far to walk the synonym links, 1 to 4. Read only when
#'   `use_synonyms` is `TRUE`.
#' @param min_score Least word overlap, 0 to 1, for fuzzy name-search matches.
#'   Read only when `fuzzy` is `TRUE`.
#' @param fuzzy Match with [ontology_match()] instead of an exact lookup, so
#'   that `"CD14 Mono"` finds its term, and add `<column>_ontology_name` and
#'   `<column>_ontology_match` (`"exact"`, `"normalised"`, `"fuzzy"`,
#'   `"partial"`) beside the identifier. Read the rows that are not `"exact"`:
#'   the nearest name is not always the correct cell. Cannot be combined with
#'   `use_synonyms`.
#' @inheritParams ontology
#'
#' @return `x` with one new character column for each column that you named,
#'   and two more (the name of the term and the kind of match) when `fuzzy`
#'   is `TRUE`.
#'
#' @seealso [ontology()] for what the graph holds about one term.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' meta <- data.frame(celltype = c("T cell", "hepatocyte", "HeLa"))
#' MapToOntology(meta, "celltype")
#'
#' # Cell Ontology IDs
#' MapToOntology(meta, "celltype", ontology = "CL")
#'
#' # allow synonym IDs
#' MapToOntology(meta, "celltype", use_synonyms = TRUE)
#'
#' # abbreviations as authors deposit them
#' MapToOntology(data.frame(label = c("CD14 Mono", "CD4 TCM")), "label", ontology = "CL", fuzzy = TRUE)
#' }
map_to_ontology <- function(x, columns, ontology = NULL, use_synonyms = FALSE,
                            max_hops = 1, min_score = 0.7, fuzzy = FALSE,
                            con = .con()) {
  .need_api(
    con, "map_to_ontology",
    why = "The ontology graph is a separate database and is not in the dump."
  )
  check_required(columns)
  if (!is.data.frame(x)) {
    cli::cli_abort("{.arg x} must be a data frame.")
  }
  bad <- setdiff(columns, names(x))
  if (length(bad)) {
    cli::cli_abort("{.arg {bad}} {?is/are} not a column of {.arg x}.")
  }
  ontology <- .onto_source(ontology)

  # trimmed as ontology_match() trims, or a padded label misses its own row
  keys <- lapply(x[columns], function(v) .onto_trim(as.character(v)))
  labels <- unique(unlist(keys, use.names = FALSE))
  labels <- labels[!is.na(labels) & nzchar(labels)]
  if (isTRUE(fuzzy)) {
    if (isTRUE(use_synonyms)) {
      cli::cli_abort("{.arg use_synonyms} is not read when {.arg fuzzy} is {.code TRUE}.")
    }
    hits <- ontology_match(labels, ontology = ontology, min_score = min_score, con = con)
    for (column in columns) {
      at <- match(keys[[column]], hits$label)
      x[[paste0(column, "_ontology_id")]] <- hits$id[at]
      x[[paste0(column, "_ontology_name")]] <- hits$name[at]
      x[[paste0(column, "_ontology_match")]] <- hits$match[at]
    }
    return(x)
  }
  # call position resolves to ontology(). The argument filters IDs
  found <- vapply(labels, function(l) {
    onto <- ontology(l, max_hops = max_hops, children = FALSE, con = con)
    .ontology_ids(onto, ontology, use_synonyms)
  }, character(1))

  for (column in columns) {
    x[[paste0(column, "_ontology_id")]] <- unname(found[keys[[column]]])
  }
  x
}

#' CURIEs for one label
#'
#' Term CURIEs win. Synonym CURIEs fill gaps when requested.
#' @noRd
.ontology_ids <- function(onto, ontology = NULL, use_synonyms = FALSE) {
  if (nrow(onto) == 0) {
    return(NA_character_)
  }
  xrefs <- unlist(onto$xrefs[onto$relation == "term"], use.names = FALSE)
  if (!length(xrefs) && isTRUE(use_synonyms)) {
    xrefs <- unlist(onto$xrefs[onto$relation == "synonym"], use.names = FALSE)
  }
  xrefs <- .onto_ids_in(xrefs, ontology)
  if (!length(xrefs)) {
    return(NA_character_)
  }
  paste(unique(xrefs), collapse = ",")
}
