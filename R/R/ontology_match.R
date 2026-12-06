# mirrors python/src/seqout/ontology_match.py. A rule changes in fixtures/ontology-labels.json first

# abbreviations the graph lacks, or reads as a cell type only beside a marker
.onto_abbreviations <- c(
  mono = "monocyte", cmo = "classical monocyte", ncmo = "non classical monocyte",
  imo = "intermediate monocyte", cdc1 = "conventional dendritic",
  cdc2 = "conventional dendritic", tcell = "t", bcell = "b",
  mph = "macrophage", prog = "progenitor", ink = "immature natural killer",
  mnk = "mature natural killer", macro = "macrophage", mac = "macrophage",
  neut = "neutrophil", neutro = "neutrophil", eos = "eosinophil",
  baso = "basophil", eryth = "erythrocyte", ery = "erythrocyte",
  rbc = "erythrocyte", mk = "megakaryocyte", mega = "megakaryocyte",
  nk = "natural killer", nkt = "natural killer t", dc = "dendritic",
  cdc = "conventional dendritic", pdc = "plasmacytoid dendritic",
  mdc = "myeloid dendritic", tcm = "central memory t",
  tem = "effector memory t", temra = "effector memory cd45ra t",
  trm = "tissue resident memory t", ctl = "cytotoxic t",
  tfh = "follicular helper t", gdt = "gamma delta t",
  dnt = "double negative t", treg = "regulatory t",
  hsc = "hematopoietic stem", hspc = "hematopoietic stem",
  ilc = "innate lymphoid", pb = "plasmablast", asc = "antibody secreting", pc = "plasma",
  prolif = "proliferating", mem = "memory", eff = "effector",
  endo = "endothelial", epi = "epithelial", fib = "fibroblast",
  fibro = "fibroblast", smc = "smooth muscle",
  pt = "proximal tubule epithelial", podo = "podocyte", lymph = "lymphocyte"
)

# counted, these put "CD4 T" closer to "cd4 cd8 t cell" than to its own term
.onto_filler <- c("positive", "alpha", "beta", "thymus", "derived", "human")
# names that end a label, so no "cell" is appended
.onto_noun <- "(cyte|blast|phil|phage|cell|platelet|neuron|glia|mait|treg|thymocyte)$"
# heads of another lineage: "CD8 DC" and "CD4 Mono" are not T cells
.onto_other_lineage <- c(
  "dendritic", "killer", "lymphoid", "myeloid", "mast", "plasma", "stem",
  "epithelial", "endothelial", "stromal"
)
# the longest label or query the server takes
.onto_max_length <- 200L

#' One ontology, spelled as the server spells it (an empty name is no filter)
#' @noRd
.onto_source <- function(ontology) {
  if (is.null(ontology) || identical(ontology, "")) {
    return(NULL)
  }
  .check_ontologies(ontology[1])
}

#' Trim a label as Python's `str.strip()` does, no-break spaces included
#' @noRd
.onto_trim <- function(x) {
  gsub("^[\\s\u00a0]+|[\\s\u00a0]+$", "", x, perl = TRUE)
}

#' Letters a label can carry that the graph's names spell in ASCII
#'
#' The same table is in the Python client: `iconv()` transliterates by
#' platform and does not agree with it.
#' @noRd
.onto_ascii <- function(text) {
  greek <- c("\u03b1" = " alpha ", "\u03b2" = " beta ", "\u03b3" = " gamma ", "\u03b4" = " delta ")
  for (letter in names(greek)) {
    text <- gsub(letter, greek[[letter]], text, fixed = TRUE)
  }
  chartr(
    "\u00ef\u00ee\u00ed\u00ec\u00e9\u00e8\u00ea\u00eb\u00e0\u00e2\u00e4\u00e1\u00f4\u00f6\u00f3\u00f2\u00fb\u00fc\u00fa\u00f9\u00e7\u00f1",
    "iiiieeeeaaaaoooouuuucn", text
  )
}

#' Words as a set, less the filler, with each "negative" bound to its marker
#'
#' Loose words read "CD14- CD16+" as "CD14+ CD16-": both hold cd14,
#' cd16 and negative.
#' @noRd
.onto_signed <- function(tokens) {
  kept <- character(0)
  for (token in tokens) {
    if (token == "negative" && length(kept)) {
      kept[length(kept)] <- paste0(sub("-+$", "", kept[length(kept)]), "-")
    } else if (!token %in% .onto_filler) {
      kept <- c(kept, token)
    }
  }
  unique(kept)
}

#' Whether a term name negates a marker the query only names
#'
#' The graph files "cd16 monocyte" under the CD16-negative classical monocyte:
#' a synonym that lost its minus. Its other names give it away.
#' @noRd
.onto_contradicts <- function(query, name) {
  any(paste0(.onto_signed(.onto_tokens(query)), "-") %in% .onto_signed(.onto_tokens(name)))
}

#' Words of a label, lower case
#' @noRd
.onto_tokens <- function(text) {
  tokens <- strsplit(tolower(text), "[^a-z0-9]+")[[1]]
  tokens[nzchar(tokens)]
}

#' Rewrite a deposited label towards the way an ontology names the cell
#'
#' "CD14 Mono" becomes "cd14 monocyte", "CD4 TCM" becomes
#' "cd4 central memory t cell", "12_B cells" becomes "b cell".
#' @noRd
.onto_normalise <- function(label) {
  text <- sub("(?i)^(c|cl|cluster)?\\s*\\d+\\s*[:_.\\-]\\s*(?=\\D)", "", .onto_trim(label), perl = TRUE)
  text <- .onto_ascii(text)
  # "CD16-" is not "CD16+": a marker's last minus is a word, its plus is not
  # "CD3-CD56+": the minus signs the first marker. After CD4 or CD8 only in "CD4-CD8-"
  text <- gsub(
    "(?i)\\b(?:(cd[48])-(?=[a-z]*\\d[a-z0-9]*-)|(?!cd[48]-)(cd\\d+[a-z]{0,2}|lin)-(?=[a-z]*\\d[a-z0-9]*[+-]|hla-))",
    "\\1\\2 negative ", text,
    perl = TRUE
  )
  text <- gsub("(?<=[A-Za-z0-9])-(?=[\\s/,;)]|$)", " negative ", text, perl = TRUE)
  # "Bnaive", "Tmem" and "CD4T" run the lineage into its neighbour
  text <- gsub("(?i)\\b(cd[48](?=t\\b)|[bt](?=(?:naive|mem|memory)\\b))(\\w+)", "\\1 \\2", text, perl = TRUE)
  # "PlasmaCells" is two words. "pDC", "gdT" and "ncMo" are one
  text <- gsub("(?<=[a-z]{3})(?=[A-Z][a-z])", " ", text, perl = TRUE)
  out <- character(0)
  for (token in .onto_tokens(text)) {
    if (!token %in% names(.onto_abbreviations)) {
      token <- sub("(?<=[a-z]{2})(?<![sui])s$", "", token, perl = TRUE)
    }
    long <- .onto_abbreviations[token]
    out <- c(out, if (is.na(long)) token else strsplit(long, " ", fixed = TRUE)[[1]])
  }
  # "NK_1", "CD4 Naive C": a number or letter at the end is a sub-cluster
  while (length(out) > 1L && (
    grepl("^([0-9]+|[ac-su-z])$", out[length(out)]) ||
      (out[length(out)] %in% c("t", "b") && grepl(.onto_noun, out[length(out) - 1L]))
  )) {
    out <- out[-length(out)]
  }
  # a cluster number or letter is not a name, and "7 cell" finds something
  if (!any(out %in% c("t", "b") | nchar(gsub("[^a-z]", "", out)) > 1L)) {
    return("")
  }
  # "CD4 Naive" names a T cell but does not say so. "CD4 Mono" names a monocyte
  if (grepl("^cd[48]\\b", out[1], perl = TRUE) && !"t" %in% out &&
    !any(out[-1] %in% .onto_other_lineage | grepl(.onto_noun, out[-1]))) {
    out <- c(out, "t")
  }
  last <- out[length(out)]
  # "Monocyte CD14+" says what the cell is. "CD4 Naive T" has not
  if (last %in% c("t", "b") || !any(grepl(.onto_noun, out))) {
    out <- c(out, "cell")
  }
  # "cells" says nothing about which
  if (identical(out, "cell")) "" else paste(out, collapse = " ")
}

#' Share of the words of a label and a term name that the two have in common
#'
#' Both are compared as sets of words, less the filler an ontology adds.
#' @noRd
.onto_similarity <- function(label, name) {
  a <- .onto_signed(.onto_tokens(label))
  b <- .onto_signed(.onto_tokens(name))
  if (!length(a) || !length(b)) {
    return(0)
  }
  length(intersect(a, b)) / length(union(a, b))
}

#' Keep the CURIEs of one ontology, or all of them when none is named
#' @noRd
.onto_ids_in <- function(xrefs, ontology = NULL) {
  xrefs <- as.character(unlist(xrefs, use.names = FALSE))
  if (is.null(ontology)) {
    return(xrefs)
  }
  # CVCL_0030 has no colon, so the prefix ends at colon or underscore
  xrefs[sub("[:_].*$", "", xrefs) == ontology]
}

#' Pick the candidate term that reads most like the query
#'
#' Candidates arrive in the server's order, best first. That order breaks a
#' tie. `NULL` when nothing in the ontology reaches `min_score`.
#' @noRd
.onto_best <- function(query, candidates, ontology = NULL, min_score = 0.7) {
  # a term with a name that negates the query is rejected under every name
  negated <- unlist(lapply(candidates, function(c) {
    if (.onto_contradicts(query, c$name)) .onto_ids_in(c$xrefs, ontology)
  }))
  keep <- Filter(function(c) {
    ids <- .onto_ids_in(c$xrefs, ontology)
    length(ids) > 0L && !any(ids %in% negated)
  }, candidates)
  if (!length(keep)) {
    return(NULL)
  }
  scores <- vapply(keep, function(c) .onto_similarity(query, c$name), numeric(1))
  at <- which.max(scores)
  if (scores[at] < min_score) {
    return(NULL)
  }
  list(
    name = keep[[at]]$name,
    id = paste(.onto_ids_in(keep[[at]]$xrefs, ontology), collapse = ","),
    score = round(scores[at], 3)
  )
}

#' The first candidate whose name is these words and no others
#'
#' "cell" and the ontology's filler do not count: "natural killer" is
#' "natural killer cell", and "cd14 monocyte" is "cd14 positive monocyte".
#' @noRd
.onto_named_by <- function(words, candidates, ontology = NULL) {
  want <- setdiff(.onto_signed(strsplit(words, " ", fixed = TRUE)[[1]]), "cell")
  for (c in candidates) {
    ids <- .onto_ids_in(c$xrefs, ontology)
    if (length(ids) && length(want) && setequal(setdiff(.onto_signed(.onto_tokens(c$name)), "cell"), want)) {
      return(list(name = c$name, id = paste(ids, collapse = ",")))
    }
  }
  NULL
}

#' Keep each word, in turn, only while some term has every word kept
#' @noRd
.onto_keep_known <- function(words, search) {
  kept <- character(0)
  found <- list()
  for (word in setdiff(words, "cell")) {
    # sorted: the search ignores word order, so one spelling serves both passes
    trial <- sort(c(kept, word), method = "radix")
    flat <- unlist(strsplit(trial, " ", fixed = TRUE))
    signs <- grep("-$", .onto_signed(flat), value = TRUE)
    # "b" alone finds genes. "plasmablast cell" finds nothing
    spellings <- if ("cell" %in% words) {
      list(sort(c(trial, "cell"), method = "radix"), trial)
    } else {
      list(trial)
    }
    for (spelling in spellings) {
      # the search forgives a letter or two, and "hla" is not "hl"
      got <- Filter(
        function(c) {
          tokens <- .onto_tokens(c$name)
          all(flat %in% tokens) && all(signs %in% .onto_signed(tokens))
        },
        search(paste(spelling, collapse = " "))
      )
      if (length(got)) {
        kept <- c(kept, word)
        found <- got
        break
      }
    }
  }
  if (!length(found)) {
    return(NULL)
  }
  list(query = paste(sort(kept, method = "radix"), collapse = " "), found = found)
}

#' Set aside the words of a query that no term name holds
#'
#' "cd14 cd163 hla drhi monocyte" names a monocyte by markers the ontology has
#' no term for. A word stays only while some term still has every word kept so
#' far, so the order of tries decides between two words that do not go
#' together: from the right the noun is kept ("... monocyte"), from the left
#' the lineage is ("b intermediate"). Both are returned, noun-first first, each
#' with the terms found for it and without "cell", which some terms do
#' not spell out. `search` returns the terms that hold every word of a query.
#' @noRd
.onto_reductions <- function(query, search) {
  words <- .onto_items(query)
  asked <- list()
  once <- function(text) {
    # the two passes share most of their lookups
    if (is.null(asked[[text]])) {
      asked[[text]] <<- list(search(text))
    }
    asked[[text]][[1]]
  }
  out <- list()
  for (order in list(rev(words), words)) {
    reduced <- .onto_keep_known(order, once)
    if (!is.null(reduced) && is.null(out[[reduced$query]])) {
      out[[reduced$query]] <- reduced
    }
  }
  # a marker known only inside longer names is set aside too ("cd56 natural killer")
  for (kept in names(out)) {
    items <- .onto_items(kept)
    plain <- items[!grepl("[0-9]", items)]
    if (length(plain) && length(plain) < length(items)) {
      reduced <- .onto_keep_known(c(plain, words[words == "cell"]), once)
      if (!is.null(reduced) && is.null(out[[reduced$query]])) {
        out[[reduced$query]] <- reduced
      }
    }
  }
  unname(out)
}

#' Words in order, once each, with a marker and its "negative" as one item
#' @noRd
.onto_items <- function(text) {
  words <- strsplit(gsub(" negative\\b", "\rnegative", text, perl = TRUE), " ", fixed = TRUE)[[1]]
  unique(gsub("\r", " ", words[nzchar(words)], fixed = TRUE))
}

#' Find ontology terms by name, typos allowed
#'
#' Every word of the query has to be in the name, give or take a letter or
#' two. The best match comes first.
#'
#' Reads REST. The ontology graph is absent from the dump.
#'
#' @param query The name to look for.
#' @param ontology Keep only terms with an identifier from this source, for
#'   example `"CL"` for cell types. The default keeps all of them.
#' @param limit The most terms to return, 1 to 100.
#' @inheritParams ontology
#'
#' @return A tibble with one row per term: `name`, `xrefs` (a list column of
#'   source CURIEs), `has_children` and `score`, the index's relevance.
#'
#' @seealso [ontology()] for everything the graph holds about one of the
#'   names, [ontology_match()] to match many labels at once.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' OntologySearch("plasmacytoid dendritc", ontology = "CL")
#' }
ontology_search <- function(query, ontology = NULL, limit = 20, con = .con()) {
  .need_api(
    con, "ontology_search",
    why = "The ontology graph is a separate database and is not in the dump."
  )
  check_required(query)
  ontology <- .onto_source(ontology)
  res <- .api_get(
    con, "/ontology/search",
    # the server refuses a longer query
    q = substr(query, 1L, .onto_max_length), limit = limit, ontology = ontology
  )
  terms <- .as_record_list(res$terms)
  # an older server ignores the filter, so the client applies it here also
  terms <- Filter(function(t) length(.onto_ids_in(t$xrefs, ontology)) > 0L, terms)
  tibble::tibble(
    name = vapply(terms, function(t) .pnt_chr(t$name), character(1)),
    xrefs = lapply(terms, function(t) as.character(unlist(t$xrefs, use.names = FALSE))),
    has_children = vapply(terms, function(t) isTRUE(t$has_children), logical(1)),
    score = vapply(terms, function(t) .pnt_num(t$score), numeric(1))
  )
}

#' Match free-text labels to ontology terms
#'
#' Submitters name the same cell in many ways: `"CD14 Mono"`,
#' `"CD14+ Monocytes"`, `"12_classical monocytes"`. Each label is tried as
#' typed, then rewritten towards the ontology's wording (`"CD14 Mono"` to
#' `"cd14 monocyte"`), then searched for by name with [ontology_search()].
#' The first step that finds a term in `ontology` wins.
#'
#' A label that is not a cell type (`"Doublet"`, `"Unknown"`) stays unmatched.
#' Read the result before you rely on it: a name search returns the closest
#' name, and the closest name is not always the right cell.
#'
#' Reads REST. The ontology graph is absent from the dump. The API allows 100
#' requests a minute and a label costs three or more, so a few hundred labels
#' take some minutes.
#'
#' @param labels Character. The labels. Repeats and `NA` are dropped.
#' @param ontology The source to match in, for example `"CL"`. The default
#'   takes a term from any source, which lets a gene symbol claim a label.
#' @param min_score Least word overlap, 0 to 1, for a name-search match.
#' @inheritParams ontology
#'
#' @return A tibble with one row per distinct label: `label`, `query` (the
#'   rewritten label), `id`, `name` (the term as the graph spells it), `match`
#'   and `score`. `match` is `"exact"`, `"normalised"`, `"fuzzy"` (found by
#'   name search), `"partial"` (found once words the ontology has no term for,
#'   such as marker genes, were set aside) or `NA`.
#'
#' @seealso [map_to_ontology()] to add the identifiers to a data frame, by
#'   exact lookup or, with `fuzzy = TRUE`, by this function.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' OntologyMatch(c("CD14 Mono", "CD4 TCM", "B cells", "Doublet"), ontology = "CL")
#' }
ontology_match <- function(labels, ontology = NULL, min_score = 0.7, con = .con()) {
  .need_api(
    con, "ontology_match",
    why = "The ontology graph is a separate database and is not in the dump."
  )
  check_required(labels)
  ontology <- .onto_source(ontology)
  labels <- unique(.onto_trim(as.character(labels)))
  labels <- labels[!is.na(labels) & nzchar(labels)]
  # "B cells" and "12_B cells" normalise alike and share their lookups
  asked <- new.env(parent = emptyenv())
  rows <- lapply(labels, .onto_match_one, ontology = ontology, min_score = min_score, con = con, asked = asked)
  field <- function(name, missing) {
    vapply(rows, function(r) r[[name]] %||% missing, missing)
  }
  tibble::tibble(
    label = labels,
    query = field("query", NA_character_),
    id = field("id", NA_character_),
    name = field("name", NA_character_),
    match = field("match", NA_character_),
    score = field("score", NA_real_)
  )
}

#' One label through the three steps: as typed, rewritten, name search
#' @noRd
.onto_match_one <- function(label, ontology, min_score, con, asked = new.env(parent = emptyenv())) {
  # wrapped in a list: a term that is not there is an answer too
  once <- function(key, value) {
    if (is.null(asked[[key]])) assign(key, list(value), envir = asked)
    asked[[key]][[1]]
  }
  query <- .onto_normalise(label)
  # the server refuses a longer term, and no cell type is that long
  if (!nzchar(query) || max(nchar(label), nchar(query)) > .onto_max_length) {
    return(list(query = query))
  }
  tries <- c(exact = label, if (query != tolower(label)) c(normalised = query))
  for (kind in names(tries)) {
    term <- once(paste0("term\r", tries[[kind]]), .api_get(
      con, "/ontology/term",
      term = tries[[kind]], max_hops = 1, children = "false", null_on = 404L
    ))
    synonyms <- if (is.data.frame(term$synonyms)) term$synonyms$name else unlist(lapply(term$synonyms, `[[`, "name"))
    negated <- any(vapply(as.character(synonyms), function(n) .onto_contradicts(query, n), logical(1)))
    ids <- .onto_ids_in(term$xrefs, ontology)
    if (length(ids) && !negated) {
      return(list(
        query = query, id = paste(ids, collapse = ","), name = .pnt_chr(term$name),
        match = kind, score = 1
      ))
    }
  }
  search <- function(text) {
    once(paste0("search\r", text), {
      hits <- ontology_search(text, ontology = ontology, limit = 100, con = con)
      unname(Map(function(n, x) list(name = n, xrefs = x), hits$name, hits$xrefs))
    })
  }
  found <- .onto_best(query, search(query), ontology, min_score)
  if (!is.null(found)) {
    return(c(list(query = query), found, list(match = "fuzzy")))
  }
  # the remainder must be a term word for word: "proliferating cell" names none
  for (r in .onto_reductions(query, search)) {
    found <- .onto_named_by(r$query, r$found, ontology)
    if (!is.null(found)) {
      found$score <- round(.onto_similarity(query, found$name), 3)
      return(c(list(query = query), found, list(match = "partial")))
    }
  }
  list(query = query)
}
