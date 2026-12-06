#' Spread the submitter's characteristics into one column each
#'
#' GEO channels become columns. Colliding submitter keys are made unique.
#' @noRd
.unnest_characteristics <- function(samples) {
  if (!is.data.frame(samples) || nrow(samples) == 0) {
    return(samples)
  }

  chars <- lapply(
    seq_len(nrow(samples)),
    function(i) .characteristics_of(as.list(samples[i, ]))
  )
  keys <- unique(unlist(lapply(chars, names), use.names = FALSE))
  if (length(keys) == 0) {
    return(samples)
  }

  cols <- lapply(keys, function(k) {
    vapply(chars, function(ch) .flatten_value(ch[[k]]), character(1))
  })
  names(cols) <- keys

  out <- samples[
    , setdiff(names(samples), c("channels", "characteristics", "attributes_json")),
    drop = FALSE
  ]
  out <- cbind(out, tibble::as_tibble(cols))
  names(out) <- make.unique(names(out))
  tibble::as_tibble(out)
}


#' Characteristics of one sample row, whichever shape the backend used
#'
#' GEO uses tag/text pairs. SRA uses named `attributes_json`.
#' @noRd
.characteristics_of <- function(row) {
  raw <- row$characteristics %||% row$channels %||% row$attributes_json %||% NULL
  if (is.null(raw)) {
    return(list())
  }
  while (is.list(raw) && length(raw) == 1 && is.null(names(raw)) && is.list(raw[[1]])) {
    raw <- raw[[1]]
  }
  if (is.list(raw) && !is.null(raw$Characteristics)) {
    raw <- raw$Characteristics
  }
  if (!is.null(names(raw)) && !any(c("@tag", "#text") %in% names(raw))) {
    return(as.list(raw))
  }
  # a sample with one characteristic sends the pair itself, not a list of pairs
  if ("@tag" %in% names(raw)) {
    raw <- list(raw)
  }
  out <- list()
  for (item in raw) {
    if (is.list(item) && !is.null(item[["@tag"]])) {
      out[[as.character(item[["@tag"]])]] <- as.character(item[["#text"]] %||% NA_character_)
    }
  }
  out
}

#' The path of an example file that the package ships
#'
#' The examples are small excerpts of deposited counts tables and of gene
#' annotations. They let the documentation run with no download.
#'
#' @param file The path of one example, for example
#'   `"sex/GSE135251-liver-excerpt.tsv.gz"`. The default lists the examples.
#'
#' @return The full path of `file`. With no `file`, the paths of all the
#'   examples, relative to the example directory.
#'
#' @export
#' @examples
#' SeqoutExample()
#' read.delim(SeqoutExample("sex/GSE135251-liver-excerpt.tsv.gz"), row.names = 1)[1:3, 1:2]
seqout_example <- function(file = NULL) {
  if (is.null(file)) {
    return(list.files(system.file("extdata", package = "seqout"), recursive = TRUE))
  }
  system.file("extdata", file, package = "seqout", mustWork = TRUE)
}
