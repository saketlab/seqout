#' List count-matrix units for a GEO, ArrayExpress or GEA accession
#'
#' Groups supplementary files into readable units and downloads nothing.
#'
#' A unit is a 10x triplet, CellRanger `.h5`, `.h5ad`, `.h5mu`, `.loom`,
#' `.rds`/`.RData`, tar, NanoString `.RCC`/GeoMx `.dcc`, or delimited table.
#'
#' `has_metadata` means embedded metadata or a named sidecar was found.
#'
#' `preferred` ranks requested assay, filtered output, then format.
#'
#' 10x feature class follows `assay`. `feature_type` overrides it.
#'
#' `assay` in the returned table names the modality read from the file names,
#' `NA` when none is named. A sample with several becomes a multimodal
#' object.
#'
#' @param accession A GSE or GSM accession, or an ArrayExpress or DDBJ GEA
#'   experiment (`E-MTAB-*`, `E-GEAD-*`). An experiment attaches its files to the
#'   experiment, not to a sample, so its units carry no sample accession.
#' @param assay Assay preference: `"rna"` (default), `"adt"`, `"hto"`,
#'   `"atac"`, or `NULL`.
#' @param feature_type 10x feature class to keep. Overrides the one implied by
#'   `assay`. `NULL` takes the class that `assay` implies. With `assay = NULL`
#'   as well, every row is kept.
#' @param cache_dir Where downloads land. Defaults to a per-accession directory
#'   under [tools::R_user_dir()], reused across sessions.
#' @param progress Show download and read progress. `FALSE` suppresses it.
#' @param con A `seqout_connection`. Defaults to the shared REST connection.
#'   An ArrayExpress or GEA accession (`E-*`) needs a REST connection, because
#'   its file list is absent from the dump.
#'
#' @return A tibble, one row per readable unit.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' counts <- SeqoutListCounts("GSE297547", cache_dir = tempdir())
#' counts[, c("unit", "sample", "format", "preferred")]
#' }
#'
#' \dontrun{
#' # downloads the matrix from NCBI GEO
#' m <- SeqoutMatrix(counts, sample = "GSM8994520")
#'
#' "GSE297547" |>
#'   SeqoutListCounts() |>
#'   SeqoutMatrix(sample = "GSM8994520")
#' }
seqout_counts <- function(accession, assay = "rna", feature_type = NULL,
                          cache_dir = NULL, progress = TRUE, con = .con()) {
  .check_connection(con)
  rlang::check_required(accession)

  accession <- toupper(trimws(accession))
  if (!.in_archive(accession, .geo_archives)) {
    cli::cli_abort(c(
      "{.val {accession}}: only GEO (GSE, GSM), ArrayExpress and DDBJ GEA (E-*) accessions carry counts files.",
      i = "Other archives hold reads only; see {.fn download_runs}."
    ))
  }
  if (is.null(feature_type) && !is.null(assay)) {
    feature_type <- .assay_feature_type(assay)
  }
  if (is.null(cache_dir)) {
    cache_dir <- file.path(tools::R_user_dir("seqout", "cache"), "counts", accession)
  }

  handle <- structure(
    list(
      con = con, accession = accession, assay = assay,
      feature_type = feature_type, cache_dir = cache_dir,
      progress = isTRUE(progress),
      cache = new.env(parent = emptyenv())
    ),
    class = "seqout_counts"
  )
  units <- .counts_units(handle, preferred_only = FALSE)
  out <- .units_tibble(units)
  structure(out, class = c("seqout_counts", class(out)), .counts_handle = handle)
}


#' @export
`$.seqout_counts` <- function(x, name) {
  if (name %in% names(x)) {
    return(NextMethod("$"))
  }
  handle <- attr(x, ".counts_handle", exact = TRUE)
  if (!is.null(handle) && name %in% names(handle)) {
    return(handle[[name]])
  }
  cli::cli_abort(c(
    "{.val {name}} is not a column of the counts table.",
    i = "Columns: {.field {names(x)}}."
  ))
}

#' The handle behind a counts table, or the handle itself
#'
#' `$` on the table prefers columns, and the units table has its own `assay`
#' (one per unit), so internals read handle fields through this.
#' @noRd
.handle <- function(x) {
  attr(x, ".counts_handle", exact = TRUE) %||% x
}

#' @noRd
.counts_files <- function(x) {
  x <- .handle(x)
  if (exists("files", envir = x$cache, inherits = FALSE)) {
    return(base::get("files", envir = x$cache))
  }
  con <- x$con

  if (startsWith(x$accession, "GSM")) {
    urls <- .supplementary_urls(con, x$accession, sample = TRUE)
    if (length(urls) == 0) {
      urls <- .supplementary_of(con, "geo_samples", x$accession)[[1]]
    }
    rows <- .counts_file_rows(urls, x$accession)
    assign("n_samples", 1L, envir = x$cache)
  } else if (startsWith(x$accession, "E-")) {
    # the file list comes first: it refuses the Parquet backend
    urls <- as.character(supplementary_files(x$accession, con)[["url"]])
    # a GEA raw tarball outranks the processed one
    urls <- urls[!is.na(urls) & !grepl("^raw_data_files\\.", basename(urls))]
    # an experiment without a sample table still has files
    samples <- tryCatch(project_samples(x$accession, con = con), error = function(e) NULL)
    assign("samples", samples, envir = x$cache)
    assign("n_samples", NROW(samples), envir = x$cache)
    rows <- .counts_file_rows(urls, NA_character_)
  } else {
    samples <- project_samples(x$accession, con = con)
    assign("samples", samples, envir = x$cache)
    plat_col <- samples[["platform"]] %||% samples[["platform_ref"]]
    plat_by_sample <- if (!is.null(plat_col) && length(plat_col) == nrow(samples)) {
      stats::setNames(as.character(plat_col), samples$accession)
    } else {
      character(0)
    }
    supp <- samples$supplementary_data
    by_sample <- if (is.character(supp)) {
      stats::setNames(.urls_in_json(supp), samples$accession)
    } else if (is.list(supp)) {
      stats::setNames(lapply(supp, .urls_in_records), samples$accession)
    } else {
      .supplementary_of(con, "geo_samples", samples$accession)
    }
    assign("n_samples", length(by_sample), envir = x$cache)
    sample_rows <- lapply(names(by_sample), function(acc) {
      plat <- if (acc %in% names(plat_by_sample)) plat_by_sample[[acc]] else NA_character_
      .counts_file_rows(by_sample[[acc]], acc, platform = plat)
    })
    rows <- unlist(sample_rows, recursive = FALSE, use.names = FALSE)
    if (is.null(rows)) {
      rows <- list()
    }
    seen <- vapply(rows, function(r) r$url, character(1))
    series_urls <- .supplementary_urls(con, x$accession, sample = FALSE)
    if (length(series_urls) == 0) {
      series_urls <- .supplementary_of(con, "geo_series", x$accession)[[1]]
    }
    series_urls <- series_urls[!series_urls %in% seen]
    rows <- c(rows, .counts_file_rows(series_urls, NA_character_))
  }

  files <- .records_to_tibble(rows)
  assign("files", files, envir = x$cache)
  files
}

#' @noRd
.counts_file_rows <- function(urls, sample, platform = NA_character_) {
  if (length(urls) == 0) {
    return(list())
  }
  roles <- file_role(urls)
  file_names <- basename(urls)
  samples <- rep(sample, length(urls))
  plat <- if (length(platform) == 1L && !is.na(platform) && nzchar(platform)) {
    as.character(platform)
  } else {
    NA_character_
  }
  lapply(seq_along(urls), function(i) {
    list(
      url = urls[i], role = roles[i], sample = samples[i],
      platform = plat, member = NA_character_, name = file_names[i]
    )
  })
}

#' Supplementary URLs from parsed JSON records
#'
#' URLs can be bare strings or stored under `#text` or `url`.
#' @noRd
.urls_in_records <- function(raw) {
  if (length(raw) == 0) {
    return(character(0))
  }
  urls <- vapply(raw, function(item) {
    if (is.character(item)) item[1] else (item[["#text"]] %||% item[["url"]] %||% NA_character_)
  }, character(1))
  urls <- unname(urls[!is.na(urls)])
  urls[grepl("^(https?|ftp)://", urls, ignore.case = TRUE)]
}

#' Supplementary URLs from GEO JSON strings
#'
#' URLs can be bare strings or stored under `#text` or `url`.
#'
#' @return A list of character vectors, one per input string.
#' @noRd
.urls_in_json <- function(x) {
  x[is.na(x)] <- ""
  # a keyed value, or a bare string of the array (one a colon follows is a key)
  pattern <- "\"(?:#text|url)\":\\s*\"[^\"]*\"|[\\[,]\\s*\"[^\"]*\"(?!\\s*:)"
  hits <- regmatches(x, gregexpr(pattern, x, perl = TRUE))
  lapply(hits, function(h) {
    urls <- sub("^.*\"([^\"]*)\"$", "\\1", h)
    # GEO writes the literal NONE for a sample with no file
    urls[grepl("^(https?|ftp)://", urls, ignore.case = TRUE)]
  })
}

#' Supplementary file URLs for many accessions in one query
#'
#' DuckDB can unnest series JSON in one query. API fallback reads per accession.
#'
#' @return A list of character vectors, one per accession, in the order given.
#' @noRd
.supplementary_of <- function(con, table, accessions) {
  accessions <- unique(accessions[!is.na(accessions)])
  if (length(accessions) == 0) {
    return(list(character(0)))
  }
  levels <- factor(accessions, levels = accessions)
  sql <- sprintf("
    SELECT t.accession AS accession,
      coalesce(
        json_extract_string(j, '$.\"#text\"'),
        json_extract_string(j, '$.url'),
        json_extract_string(j, '$')
      ) AS url
    FROM %s t,
         LATERAL (SELECT unnest(from_json(t.supplementary_data, '[\"json\"]')) AS j)
    WHERE t.accession IN (%s)
  ", table, paste(rep("?", length(accessions)), collapse = ", "))

  df <- if (identical(con$backend, "parquet")) {
    tryCatch(.db_query(con, sql, params = as.list(accessions)), error = function(e) NULL)
  }
  if (is.null(df)) {
    urls <- lapply(accessions, function(a) {
      .supplementary_urls(con, a, sample = !identical(table, "geo_series"))
    })
    names(urls) <- accessions
    return(urls)
  }
  df <- df[!is.na(df$url) & grepl("^(https?|ftp)://", df$url, ignore.case = TRUE), , drop = FALSE]
  split(df$url, factor(df$accession, levels = levels(levels)))
}

#' @noRd
.supplementary_urls <- function(con, accession, sample = TRUE) {
  path <- if (sample) paste0("/sample-detail/", accession) else paste0("/project/", accession)
  res <- tryCatch(.api_get(con, path), error = function(e) NULL)
  if (is.null(res)) {
    return(character(0))
  }
  .urls_in_records(res$supplementary_data %||% res$sample$supplementary_data %||% list())
}

#' @noRd
.counts_units <- function(x, preferred_only = TRUE) {
  x <- .handle(x)
  if (!exists("units", envir = x$cache, inherits = FALSE)) {
    assign("units", .group_units(.counts_files(x), x$accession, x$assay), envir = x$cache)
  }
  units <- base::get("units", envir = x$cache)
  if (preferred_only) Filter(function(u) isTRUE(u$preferred), units) else units
}

#' @noRd
.units_tibble <- function(units) {
  tibble::tibble(
    unit = vapply(units, function(u) u$label, character(1)),
    sample = vapply(units, function(u) u$sample %||% NA_character_, character(1)),
    format = vapply(units, function(u) u$fmt, character(1)),
    assay = vapply(units, .unit_modality, character(1)),
    preferred = vapply(units, function(u) isTRUE(u$preferred), logical(1)),
    has_metadata = vapply(units, .unit_has_metadata, logical(1)),
    n_files = vapply(units, function(u) length(u$files), integer(1)),
    files = vapply(units, function(u) {
      paste(vapply(u$files, function(f) f$name, character(1)), collapse = ", ")
    }, character(1))
  )
}

#' Choose which samples of a study to read
#'
#' Keeps samples that match [sample_search()] with a readable unit.
#'
#' Reads the REST API, as [sample_search()] does. A `counts` table built on a
#' Parquet connection aborts.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()], built on a
#'   GSE.
#' @param ... Filters for [sample_search()], by name, such as
#'   `tissue = "liver"`. `study_accession` comes from `counts`.
#' @param min_cell_count Smallest cell count to keep. Samples with no recorded
#'   count go too. `NULL` keeps everything. When the filter leaves no sample,
#'   as in a bulk study that records no cell counts, the search runs again
#'   without it and a message says so.
#'
#' @return Matching samples, sorted by cells, with `unit` and `format`.
#'
#' @seealso [seqout_counts()] for every unit, unfiltered.
#'
#' @export
#' @examples
#' \dontrun{
#' counts <- seqout_counts("GSE182159")
#' liver <- counts_samples(counts, tissue = "liver", min_cell_count = 1000)
#' m <- seqout_matrix(counts, sample = liver$unit[1])
#' }
counts_samples <- function(counts, ..., min_cell_count = 1L) {
  .check_counts(counts)
  h <- .handle(counts)
  accession <- h$accession
  if (startsWith(accession, "E-")) {
    cli::cli_abort(c(
      "{accession} attaches its files to the experiment, so no unit belongs to a sample.",
      i = "Select a unit by its label: see {.fn seqout_units}."
    ))
  }
  if (!startsWith(accession, "GSE")) {
    cli::cli_abort(c(
      "{accession} is a single sample.",
      i = "Give {.fn seqout_counts} a GSE to select within it."
    ))
  }
  rows <- sample_search(
    study_accession = accession, ...,
    min_cell_count = min_cell_count, con = h$con
  )
  if (nrow(rows) == 0 && !is.null(min_cell_count)) {
    # bulk samples record no cell count, so the single-cell default drops them
    rows <- sample_search(
      study_accession = accession, ...,
      min_cell_count = NULL, con = h$con
    )
    if (nrow(rows) > 0) {
      cli::cli_inform(
        "No sample in {accession} records a cell count; ignoring {.arg min_cell_count}."
      )
    }
  }
  out <- .with_units(rows, counts[counts$preferred, , drop = FALSE])
  if (nrow(out) == 0 && nrow(rows) > 0) {
    cli::cli_warn(c(
      "{nrow(rows)} sample{?s} matched the filters, but none ships a counts file.",
      i = "Inspect the table from {.fn seqout_counts} to see what {accession} ships."
    ))
  }
  out
}

#' Join the annotated samples to the unit each one is read from
#' @noRd
.with_units <- function(rows, m) {
  i <- match(rows$sample, m$sample)
  out <- rows[!is.na(i), , drop = FALSE]
  i <- i[!is.na(i)]
  out$unit <- m$unit[i]
  out$format <- m$format[i]

  cells <- out[["cells"]]
  if (is.null(cells) || all(is.na(cells))) cells <- out[["cell_count"]]
  if (!is.null(cells)) {
    out <- out[order(cells, decreasing = TRUE, na.last = TRUE), , drop = FALSE]
  }
  front <- intersect(c("sample", "unit", "format", "cells", "tissue"), names(out))
  out[c(front, setdiff(names(out), front))]
}

#' The study's sample table, one row per sample
#'
#' The submitter's characteristics spread into one column each. Reuses the
#' sample record [seqout_counts()] fetched.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#'
#' @return A tibble, one row per sample of the study.
#'
#' @seealso [counts_samples()] for the harmonised cohort fields.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' counts <- SeqoutListCounts("GSE135251", cache_dir = tempdir())
#' col_data <- CountsDesign(counts)
#' }
counts_design <- function(counts) {
  .check_counts(counts)
  .sample_rows(counts)
}

#' The readable units behind a counts table
#'
#' Nothing is downloaded unless `expand_tar = TRUE`. A unit is the smallest
#' group of files that reads as one matrix.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#' @param preferred_only Return only the preferred unit per sample.
#' @param expand_tar List each unit inside a `.tar`, `.tar.gz` or `.zip`
#'   archive on its own row, with the columns of a deposited sample table.
#'   This downloads the archive and reads no matrix.
#'
#' @return A tibble, one row per unit, with `unit`, `sample`, `platform`,
#'   `format`, `assay`, `preferred`, `has_metadata`, `cached` (`"cached"`,
#'   `"partial"` or `"missing"`: how much of the unit is on disk), `n_files`, `files` and
#'   `metadata_files`.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' counts <- SeqoutListCounts("GSE126848", cache_dir = tempdir())
#' SeqoutUnits(counts)
#' }
seqout_units <- function(counts, preferred_only = TRUE, expand_tar = FALSE) {
  .check_counts(counts)
  units <- .counts_units(counts, preferred_only = preferred_only)
  expanded_any <- FALSE
  if (isTRUE(expand_tar) && length(units) > 0L) {
    expanded <- list()
    for (u in units) {
      if (identical(u$fmt, "tar")) {
        inner <- .expand_tar_units(counts, u, extract = FALSE)
        expanded <- c(expanded, inner)
        expanded_any <- TRUE
      } else {
        expanded[[length(expanded) + 1L]] <- u
      }
    }
    units <- expanded
  }
  names_of <- function(files) paste(vapply(files, function(f) f$name, character(1)), collapse = ", ")
  out <- .units_tibble(units)
  if (expanded_any) {
    # no GSM attached
    mids <- vapply(units, function(u) .member_sample_id(u) %||% NA_character_, character(1))
    miss <- is.na(out$sample) | !nzchar(out$sample)
    out$sample[miss] <- mids[miss]
    out <- tibble::add_column(
      out,
      tar_archive = vapply(units, function(u) u$tar_archive %||% NA_character_, character(1)),
      .after = "sample"
    )
  }
  out <- tibble::add_column(out,
    platform = vapply(units, function(u) u$platform %||% NA_character_, character(1)),
    .after = "sample"
  )
  out$metadata_files <- vapply(units, function(u) names_of(u$metadata_files), character(1))
  # one list of the cache serves every unit
  on_disk <- .cache_listing(counts)
  cached <- vapply(units, function(u) .cache_state(counts, u, on_disk), character(1))
  out <- tibble::add_column(out, cached = cached, .after = "has_metadata")
  if (expanded_any) {
    out <- .attach_units_sample_sidecar(out, counts, units)
  }
  out
}

#' The counts with this call's `progress` in place of the one it was made with
#'
#' The handle is copied, so the caller's table keeps its own setting.
#' @noRd
.with_progress <- function(counts, progress) {
  h <- attr(counts, ".counts_handle", exact = TRUE)
  if (is.null(progress) || !is.list(h)) {
    return(counts)
  }
  h$progress <- isTRUE(progress)
  attr(counts, ".counts_handle") <- h
  counts
}

#' @noRd
.effective_progress <- function(counts) {
  h <- .handle(counts)
  if (is.list(h) && !is.null(h$progress)) isTRUE(h$progress) else TRUE
}

#' How much of a unit is on disk: "cached", "partial" or "missing"
#' @noRd
.cache_state <- function(counts, unit, on_disk = .cache_listing(counts)) {
  urls <- .unit_urls(unit)
  paths <- .unit_paths(counts, urls)
  local <- .is_local_path(urls)
  # a path outside the cache is not in the list, so it is asked for itself
  have <- function(paths, local) {
    out <- basename(paths) %in% on_disk
    out[local] <- file.exists(paths[local])
    out
  }
  whole <- have(paths, local)
  if (all(whole)) {
    return("cached")
  }
  partial <- .partial_paths(paths)
  left <- have(partial, rep(local, each = length(partial) %/% length(paths)))
  if (any(whole, left)) "partial" else "missing"
}

#' The names in the cache directory, read once for a whole table of units
#' @noRd
.cache_listing <- function(counts) {
  list.files(.handle(counts)$cache_dir, all.files = TRUE, no.. = TRUE)
}

#' Download a unit's files and do not parse them
#'
#' Fetches the files of one unit into the cache directory of `counts`. Use it
#' to read the files with another tool.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#' @param sample A unit label or sample accession.
#' @param progress Show download progress. `NULL` inherits from `counts`.
#'
#' @return The paths of the downloaded files.
#'
#' @export
#' @examples
#' \dontrun{
#' # downloads the files of one unit from NCBI GEO
#' counts <- SeqoutListCounts("GSE135251", cache_dir = tempdir())
#' SeqoutCountsFiles(counts, sample = "GSM3998167")
#' }
seqout_counts_files <- function(counts, sample = NULL, progress = NULL) {
  .check_counts(counts)
  unit <- .select_unit(counts, sample)
  .fetch_unit(.with_progress(counts, progress), unit)
}

#' Read one unit as a counts matrix
#'
#' Downloads the files of one unit, unless they are cached, and reads them
#' into a features-by-observations matrix with observation and feature
#' metadata.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#' @param sample A unit label, sample accession, tarball member ID, or `"first"`
#'   for the first preferred unit. Required when the accession (or tarball)
#'   holds more than one unit.
#' @param progress Show download progress. `NULL` inherits from `counts`.
#' @param genes Keep only these features, named by row name or by any text
#'   column of `var` (a symbol where the row names are Ensembl ids). The whole
#'   file is still downloaded and read.
#' @param max_cells Cap on cells kept, sampled at random. `NULL` keeps all.
#' @param seed Integer seed for `max_cells` subsampling without changing the
#'   caller's RNG state. `NULL` uses the current RNG state.
#' @param sample_metadata Join the study's sample record onto every observation.
#' @param annotated_only Keep only the cells that a deposited cell-level table
#'   names. Use it on unfiltered droplet matrices.
#'
#' @return A `seqout_matrix`: a list with `X` (features by observations),
#'   `obs`, `var`, `kind`, `evidence`, `fmt`, `accession`, `sample`, `unit`
#'   and `source`. A spatial unit also carries `spatial_dirs` and
#'   `spatial_images`.
#'
#' @export
#' @examples
#' \dontrun{
#' # downloads the series matrix from NCBI GEO
#' counts <- SeqoutListCounts("GSE126848", cache_dir = tempdir())
#' m <- SeqoutMatrix(counts)
#' dim(m$X)
#' }
seqout_matrix <- function(counts, sample = NULL, progress = NULL, genes = NULL,
                          max_cells = NULL, seed = NULL, sample_metadata = TRUE,
                          annotated_only = FALSE) {
  .check_counts(counts)
  max_cells <- .check_max_cells(max_cells)
  counts <- .with_progress(counts, progress)
  unit <- .select_unit(counts, sample, expand_tar = TRUE)
  .with_seed(seed, {
    m <- .keep_genes(
      .read_unit(counts, unit, stream_cap = max_cells, annotated_only = annotated_only),
      genes
    )
    if (isTRUE(sample_metadata)) {
      m <- .attach_sample_metadata(.fill_sample(m), counts)
    }
    m
  })
}

#' Features that `genes` names, by row name or by any column of `var`
#' @noRd
.keep_genes <- function(m, genes) {
  if (is.null(genes)) {
    return(m)
  }
  hit <- rownames(m$X) %in% genes
  aligned <- is.data.frame(m$var) && nrow(m$var) == nrow(m$X)
  # the symbol often sits in a column while the row names hold Ensembl ids
  for (column in if (aligned) names(m$var)) {
    if (!is.numeric(m$var[[column]])) {
      hit <- hit | as.character(m$var[[column]]) %in% genes
    }
  }
  if (!any(hit)) {
    cli::cli_abort("None of the requested {.arg genes} is in the matrix.")
  }
  m$X <- m$X[hit, , drop = FALSE]
  if (aligned) {
    m$var <- m$var[hit, , drop = FALSE]
  }
  m
}

#' Read several studies into one matrix
#'
#' Each accession is read as [seqout_counts()] reads it, and the results are
#' bound on the features they share (`join = "inner"`) or on the union
#' (`join = "outer"`). `obs$dataset` names the study of each cell and
#' `obs$sample` keeps the sample of the study.
#'
#' Nothing is harmonised before the bind. Studies that name genes differently
#' (Ensembl ids in one, symbols in another) share no feature, and the bind
#' stops. See [seqout_gene_names()]. After the bind, `gene_names = TRUE`
#' replaces Ensembl identifiers with gene symbols. Label columns keep the
#' names that their authors gave them. See [map_to_ontology()].
#'
#' @param accessions GEO, ArrayExpress or GEA accessions.
#' @param genes Keep only these features in every study. See [seqout_matrix()].
#' @param max_cells Cap on cells kept per unit, sampled at random.
#' @param join `"inner"` for the shared features, `"outer"` for the union.
#' @param cache_dir Where downloads land. Each study takes its own directory
#'   below it, because two studies often ship a file of the same name.
#' @param ... Passed to [seqout_counts()], for example `progress`.
#' @param gene_names Replace Ensembl gene identifiers with gene symbols after
#'   binding. `TRUE` by default.
#' @param sample_metadata Join each study's sample record onto its cells.
#' @param skip_failed Skip a unit or study that fails to read, with a warning.
#'   By default the read stops.
#' @param annotated_only Keep only the cells that a deposited cell-level table
#'   names.
#' @inheritParams seqout_counts
#' @inheritParams seqout_matrix
#'
#' @return A `seqout_matrix`, as [seqout_matrix()] returns, with the
#'   [seqout_combine_audit()] report in `$combine_report`.
#'
#' @export
#' @examples
#' \dontrun{
#' # downloads the counts of two studies
#' pooled <- PoolCounts(c("GSE126848", "GSE135251"), cache_dir = tempdir())
#' table(pooled$obs$dataset)
#' }
pool_counts <- function(accessions, genes = NULL, max_cells = NULL,
                        join = c("inner", "outer"), cache_dir = NULL, ...,
                        gene_names = TRUE, seed = NULL, sample_metadata = TRUE,
                        skip_failed = FALSE, annotated_only = FALSE,
                        con = .con()) {
  rlang::check_required(accessions)
  join <- match.arg(join)
  accessions <- unique(as.character(accessions))
  .with_seed(seed, {
    parts <- list()
    part_labels <- character(0)
    failed <- list()
    for (accession in accessions) {
      own <- if (!is.null(cache_dir)) file.path(cache_dir, accession)
      res <- tryCatch(
        {
          counts <- seqout_counts(accession, cache_dir = own, ..., con = con)
          m <- .counts_as_seqout_matrix(
            counts,
            max_cells = max_cells, genes = genes,
            sample_metadata = sample_metadata,
            skip_failed = skip_failed, annotated_only = annotated_only
          )
          if (isTRUE(sample_metadata)) {
            m <- .attach_sample_metadata(m, counts)
          }
          m
        },
        error = function(e) {
          if (!isTRUE(skip_failed)) stop(e)
          failed[[length(failed) + 1L]] <<- list(
            unit = accession, sample = NA_character_,
            reason = conditionMessage(e),
            paths = own %||% character(0)
          )
          NULL
        }
      )
      if (!is.null(res)) {
        parts[[length(parts) + 1L]] <- res
        part_labels <- c(part_labels, accession)
      }
    }
    if (length(parts) == 0L) {
      cli::cli_abort("None of the requested studies could be read.")
    }
    out <- .bind_units(
      parts,
      labels = part_labels, join = join, label = "dataset",
      audit = TRUE, failed_units = failed
    )
    if (is.null(out$obs$sample)) out$obs$sample <- NA_character_
    ends <- c("sample", "dataset")
    out$obs <- out$obs[c(setdiff(names(out$obs), ends), ends)]
    if (isTRUE(gene_names)) {
      dots <- list(...)
      out <- .name_by_gene(out, quiet = isFALSE(dots$progress))
    } else {
      out <- .keep_gene_provenance(out)
    }
    out
  })
}

#' Convert counts to a Seurat object
#'
#' `X` becomes counts and `obs` becomes `meta.data`. For 10x Visium and other
#' spatial units with SpaceRanger coordinate, scale-factor, and tissue-image
#' files, the default assay is named `"Spatial"` and a spatial image (`VisiumV2`
#' or `FOV`) is attached under `Images(obj)` ready for `SpatialFeaturePlot()`.
#' An accession is resolved through [seqout_counts()].
#' Requires SeuratObject. A `VisiumV2` image is attached only when the Seurat
#' package is installed too.
#'
#' @param x A `seqout_matrix` from [seqout_matrix()], one GEO/ArrayExpress/GEA
#'   accession (`GSE*`, `GSM*`, `E-MTAB-*`, `E-GEAD-*`), or a `seqout_counts`
#'   tibble from [seqout_counts()].
#' @param sample Unit labels, sample accessions, tarball member IDs, a data
#'   frame from [seqout_units()] / [counts_samples()], or a function that
#'   filters the units table. `"first"` takes the first preferred unit. `NULL`
#'   reads every preferred unit and tarball member.
#' @param max_cells Cap on cells kept per unit, sampled at random. `NULL` keeps
#'   all cells.
#' @param multimodal Add each further modality found as an extra assay of the
#'   same object. `FALSE` reads the preferred unit of each sample.
#' @param sample_metadata Join the study's sample record onto every cell, by the
#'   accession the cell came from. A column already in the cell metadata wins.
#' @param fragments Download ATAC fragments files for the selected samples and
#'   record them in `SeuratObject::Misc(obj, "fragments")`, each with a
#'   `.tbi` index (see [seqout_fragments()]). When `FALSE` (the default), any
#'   deposited fragments files are still listed there without a download.
#' @param progress Show download and read progress. `FALSE` suppresses it.
#' @param ... Passed to [SeuratObject::CreateSeuratObject()].
#' @param genes Keep only these features (RNA assay), named by row name or by
#'   any text column of `var`. See [seqout_matrix()].
#' @param gene_names Name the RNA features by gene name, where the row names
#'   are Ensembl gene identifiers. The names come from the files. When the
#'   files give none, they come from [seqout_gene_names()] if the genevintage
#'   package is installed. An identifier with no name is kept.
#' @param seed Integer seed for `max_cells` subsampling without changing the
#'   caller's RNG state. `NULL` uses the current RNG state.
#' @param skip_failed Skip a unit that fails to read, with a warning. By
#'   default the read stops and names each failed unit and its cache path.
#' @param annotated_only Keep only the cells that a deposited cell-level table
#'   names. Use it on unfiltered droplet matrices.
#' @param con A `seqout_connection`, used when `x` is an accession. Defaults
#'   to the shared connection. An `E-*` accession needs a REST connection.
#'
#' @return A `Seurat` object. For two or more units,
#'   `SeuratObject::Misc(obj, "seqout_combine_report")` holds the
#'   [seqout_combine_audit()] report.
#'
#' @seealso [seqout_matrix()], [matrices()] and [seqout_combine_audit()].
#'
#' @export
#' @examples
#' \dontrun{
#' obj <- Seqout2Seurat("GSM8994520", min.cells = 3)
#'
#' obj <- Seqout2Seurat("GSE297547", sample = "GSM8994520")
#' counts <- SeqoutListCounts("GSE297547")
#' obj <- Seqout2Seurat(counts, sample = "GSM8994520")
#' }
seqout_seurat <- function(x, sample = NULL, max_cells = NULL, multimodal = TRUE,
                          sample_metadata = TRUE, fragments = FALSE,
                          progress = NULL, ..., genes = NULL, gene_names = TRUE,
                          seed = NULL, skip_failed = FALSE,
                          annotated_only = FALSE, con = .con()) {
  .need("SeuratObject", "Converting to a Seurat object")
  inp <- .with_seed(seed, .converter_input(
    x, sample, max_cells, multimodal, sample_metadata,
    fragments = fragments, progress = progress, genes = genes,
    gene_names = gene_names, skip_failed = skip_failed,
    annotated_only = annotated_only, con = con
  ))
  obj <- .seurat_multimodal(inp$mods, ...)
  if (!is.null(inp$fragments) && nrow(inp$fragments) > 0L) {
    # Misc<- calls as.list() and strips tbl_df. @misc preserves the tibble
    obj@misc[["fragments"]] <- inp$fragments
  }
  slots <- .audit_slots(inp)
  obj@misc[names(slots)] <- slots
  obj
}

#' Read the modalities when the selection carries more than one, else NULL
#'
#' `units` is the selection, resolved by the caller. `sample` names it for
#' the units of other modalities that the same samples carry.
#' @noRd
.maybe_modalities <- function(counts, units, sample, max_cells, multimodal,
                              genes = NULL, sample_metadata = FALSE,
                              skip_failed = FALSE, annotated_only = FALSE) {
  if (!isTRUE(multimodal) || is.null(counts)) {
    return(NULL)
  }
  # one .h5mu with several /mod groups
  if (length(units) == 1L && identical(units[[1]]$fmt, "h5mu")) {
    mods_h5mu <- .read_h5mu_unit_modalities(
      counts, units[[1]], max_cells,
      genes = genes, annotated_only = annotated_only
    )
    if (!is.null(mods_h5mu)) {
      return(mods_h5mu)
    }
  }
  # Defer detection errors to the single-modality reader.
  groups <- tryCatch(
    suppressWarnings(.modal_groups(counts, sample)),
    error = function(e) NULL
  )
  if (is.null(groups)) {
    return(NULL)
  }
  groups <- groups[.modal_order(names(groups))]
  if (.effective_progress(counts)) {
    cli::cli_inform(
      "Reading {length(groups)} modalit{?y/ies} ({.val {names(groups)}}) as assays."
    )
  }
  .read_modalities(
    counts, groups,
    max_cells = max_cells, genes = genes,
    sample_metadata = sample_metadata,
    skip_failed = skip_failed, annotated_only = annotated_only
  )
}

#' Keep rownames unique under Seurat's '_' -> '-' feature rename
#' @noRd
.seurat_safe_features <- function(X) {
  rn <- rownames(X)
  if (!is.null(rn) && any(grepl("_", rn, fixed = TRUE))) {
    dashed <- gsub("_", "-", rn, fixed = TRUE)
    if (anyDuplicated(dashed) > 0L) {
      rownames(X) <- make.unique(dashed)
    }
  }
  X
}

.spatial_coord_pairs <- list(
  c("pxl_col_in_fullres", "pxl_row_in_fullres"),
  c("x_centroid", "y_centroid"),
  c("centroid_x", "centroid_y"),
  c("centerx_global_px", "centery_global_px"),
  c("centerx_local_px", "centery_local_px"),
  c("center_x", "center_y"),
  c("xcoord", "ycoord"),
  c("x_um", "y_um"),
  c("x_location", "y_location"),
  c("roicoordinatex", "roicoordinatey"),
  c("roi.coordinate.x", "roi.coordinate.y"),
  c("roi_coordinate_x", "roi_coordinate_y"),
  c("spatial_x", "spatial_y"),
  c("sdimx", "sdimy"),
  c("imagecol", "imagerow"),
  c("x", "y")
)

#' Return `c(x_col, y_col)` spatial coordinate column names in `obs`, or `NULL`
#' @noRd
.detect_spatial_coords <- function(obs) {
  if (!is.data.frame(obs) || nrow(obs) == 0L || ncol(obs) < 2L) {
    return(NULL)
  }
  low_names <- tolower(trimws(names(obs)))
  for (pair in .spatial_coord_pairs) {
    ix <- match(pair[1], low_names, nomatch = 0L)
    iy <- match(pair[2], low_names, nomatch = 0L)
    if (ix == 0L || iy == 0L) next
    vx <- obs[[ix]]
    vy <- obs[[iy]]
    if (is.logical(vx) || is.logical(vy)) next
    nx <- suppressWarnings(as.numeric(vx))
    ny <- suppressWarnings(as.numeric(vy))
    if (any(is.finite(nx) & is.finite(ny))) {
      return(c(names(obs)[ix], names(obs)[iy]))
    }
  }
  NULL
}

#' Coerce a dense or triangular matrix to dgCMatrix so Seurat does not warn
#' @noRd
.seurat_matrix <- function(X) {
  X <- .seurat_safe_features(X)
  if ((is.matrix(X) || methods::is(X, "Matrix")) && !methods::is(X, "dgCMatrix") &&
    requireNamespace("Matrix", quietly = TRUE)) {
    X <- methods::as(
      methods::as(methods::as(X, "dMatrix"), "generalMatrix"),
      "CsparseMatrix"
    )
  }
  X
}

#' @noRd
.seurat_multimodal <- function(mods, ...) {
  lead <- mods[[1]]
  args <- list(...)
  args$counts <- .seurat_matrix(lead$X)
  if (is.null(args$meta.data) && ncol(lead$obs) > 0) {
    args$meta.data <- lead$obs
  }
  coord_pair <- .detect_spatial_coords(lead$obs)
  has_spatial <- length(lead$spatial_dirs) > 0L ||
    length(lead$spatial_images) > 0L ||
    !is.null(coord_pair)
  default_assay <- if (has_spatial && identical(names(mods)[[1]], "rna")) {
    "Spatial"
  } else {
    .assay_name(names(mods)[[1]])
  }
  args$assay <- args$assay %||% default_assay
  obj <- do.call(SeuratObject::CreateSeuratObject, args)
  # by position: Seurat rewrites "_" in feature names
  if (ncol(lead$var) > 0 && nrow(lead$var) == nrow(obj[[args$assay]])) {
    var <- lead$var
    rownames(var) <- rownames(obj[[args$assay]])
    obj[[args$assay]] <- SeuratObject::AddMetaData(obj[[args$assay]], metadata = var)
  }
  for (m in names(mods)[-1]) {
    X <- .seurat_matrix(mods[[m]]$X[, colnames(obj), drop = FALSE])
    obj[[.assay_name(m)]] <- SeuratObject::CreateAssayObject(counts = X)
  }
  if (has_spatial) {
    obj <- .attach_seurat_spatial(obj, lead, assay = args$assay, coord_pair = coord_pair)
  }
  obj
}

#' A Seurat image key from a slice label, or from its position
#' @noRd
.slice_name <- function(raw_name, i) {
  slice_name <- gsub("[^A-Za-z0-9]", "", if (nzchar(raw_name)) raw_name else paste0("slice", i))
  if (nzchar(slice_name)) slice_name else paste0("slice", i)
}

#' Cut a spatial image down to the cells of the object, or NULL when it shares none
#'
#' @param guarded An image deposited inside an object can be of a class the
#'   SeuratObject generics reject. Each step then falls back and does not fail.
#' @noRd
.fit_slice <- function(img, raw_name, obj_cells, assay, guarded = FALSE) {
  attempt <- function(expr, otherwise) {
    if (guarded) tryCatch(expr, error = function(e) otherwise) else expr
  }
  img_cells <- attempt(SeuratObject::Cells(img), character(0))
  if (guarded && length(img_cells) == 0L) {
    return(NULL)
  }
  if (!any(img_cells %in% obj_cells) && nzchar(raw_name)) {
    prefixed <- paste0(raw_name, "_", img_cells)
    if (any(prefixed %in% obj_cells)) {
      img <- attempt(SeuratObject::RenameCells(img, new.names = prefixed), img)
      img_cells <- if (guarded) attempt(SeuratObject::Cells(img), img_cells) else prefixed
    }
  }
  shared <- intersect(obj_cells, img_cells)
  if (length(shared) == 0L) {
    return(NULL)
  }
  img <- attempt(img[shared], NULL)
  if (guarded && is.null(img)) {
    return(NULL)
  }
  attempt(SeuratObject::DefaultAssay(img) <- assay, NULL)
  img
}

#' Attach VisiumV2, native S4 spatial images, or per-slice Centroids FOVs onto Seurat
#' @noRd
.attach_seurat_spatial <- function(obj, lead, assay, coord_pair) {
  dirs <- lead$spatial_dirs
  attached_any <- FALSE
  obj_cells <- colnames(obj)
  if (is.list(dirs) && length(dirs) > 0L && requireNamespace("Seurat", quietly = TRUE)) {
    for (i in seq_along(dirs)) {
      sd <- dirs[[i]]
      raw_name <- names(dirs)[i] %||% ""
      slice_name <- .slice_name(raw_name, i)
      img_name <- if (file.exists(file.path(sd, "tissue_lowres_image.png"))) {
        "tissue_lowres_image.png"
      } else if (file.exists(file.path(sd, "tissue_hires_image.png"))) {
        "tissue_hires_image.png"
      } else {
        NULL
      }
      if (is.null(img_name) || !file.exists(file.path(sd, "scalefactors_json.json")) ||
        length(Sys.glob(file.path(sd, "*tissue_positions*.csv"))) == 0L) {
        next
      }
      img <- tryCatch(
        Seurat::Read10X_Image(
          image.dir = sd, image.name = img_name,
          assay = assay, slice = slice_name, filter.matrix = FALSE
        ),
        error = function(e) NULL
      )
      if (is.null(img)) next
      # VisiumV2 scales coordinates by scale.factors$lowres. Swap hires when only hires exists
      if (identical(img_name, "tissue_hires_image.png") &&
        inherits(img, "VisiumV2") && !is.null(img@scale.factors[["hires"]])) {
        img@scale.factors[["lowres"]] <- img@scale.factors[["hires"]]
      }
      img <- .fit_slice(img, raw_name, obj_cells, assay)
      if (is.null(img)) next
      obj[[slice_name]] <- img
      attached_any <- TRUE
    }
  }
  # a spatial Seurat .rds brings its own @images
  imgs <- lead$spatial_images
  if (!attached_any && is.list(imgs) && length(imgs) > 0L) {
    for (i in seq_along(imgs)) {
      img <- imgs[[i]]
      raw_name <- names(imgs)[i] %||% ""
      slice_name <- .slice_name(raw_name, i)
      img <- .fit_slice(img, raw_name, obj_cells, assay, guarded = TRUE)
      if (is.null(img)) next
      obj[[slice_name]] <- img
      attached_any <- TRUE
    }
  }
  # nothing attached yet: a Centroids FOV from the coordinates
  if (!attached_any && !is.null(coord_pair) && nrow(lead$obs) == length(obj_cells)) {
    # Seurat's Visium convention: image row on x, image col on y
    if (identical(tolower(coord_pair), c("pxl_col_in_fullres", "pxl_row_in_fullres"))) {
      cx <- suppressWarnings(as.numeric(lead$obs[[coord_pair[2]]]))
      cy <- suppressWarnings(as.numeric(lead$obs[[coord_pair[1]]]))
    } else {
      cx <- suppressWarnings(as.numeric(lead$obs[[coord_pair[1]]]))
      cy <- suppressWarnings(as.numeric(lead$obs[[coord_pair[2]]]))
    }
    samp_vec <- if ("sample" %in% names(lead$obs)) as.character(lead$obs[["sample"]]) else NULL
    uniq_samps <- if (!is.null(samp_vec)) unique(samp_vec[!is.na(samp_vec) & nzchar(samp_vec)]) else character(0)
    groups <- if (length(uniq_samps) > 1L) {
      stats::setNames(lapply(uniq_samps, function(s) which(!is.na(samp_vec) & samp_vec == s)), uniq_samps)
    } else {
      raw_s <- if (length(uniq_samps) == 1L) {
        uniq_samps[1]
      } else if (length(lead$sample) == 1L && !is.na(lead$sample) && nzchar(lead$sample)) {
        lead$sample
      } else if (length(lead$accession) == 1L && !is.na(lead$accession) && nzchar(lead$accession)) {
        lead$accession
      } else {
        "slice1"
      }
      stats::setNames(list(seq_along(obj_cells)), raw_s)
    }
    used_names <- character(0)
    for (g_i in seq_along(groups)) {
      idx <- groups[[g_i]]
      sub_coords <- data.frame(x = cx[idx], y = cy[idx], row.names = obj_cells[idx])
      sub_coords <- sub_coords[is.finite(sub_coords$x) & is.finite(sub_coords$y), , drop = FALSE]
      if (nrow(sub_coords) == 0L) next
      raw_n <- names(groups)[g_i] %||% ""
      acc_hit <- regmatches(raw_n, regexpr("^GS[EM][0-9]+", raw_n))
      base_nm <- if (length(acc_hit) == 1L && nzchar(acc_hit)) {
        acc_hit
      } else {
        gsub("[^A-Za-z0-9]", "", raw_n)
      }
      if (!nzchar(base_nm)) base_nm <- paste0("slice", g_i)
      slice_nm <- if (base_nm %in% used_names) paste0(base_nm, g_i) else base_nm
      used_names <- c(used_names, slice_nm)
      fov <- tryCatch(
        SeuratObject::CreateFOV(
          sub_coords,
          type = "centroids", assay = assay,
          key = SeuratObject::Key(slice_nm, quiet = TRUE)
        ),
        error = function(e) NULL
      )
      if (!is.null(fov)) obj[[slice_nm]] <- fov
    }
  }
  obj
}

#' Convert counts to a SingleCellExperiment
#'
#' `X` becomes `counts`, `obs` becomes `colData`, `var` becomes `rowData`.
#' An accession is resolved through [seqout_counts()].
#' Requires SingleCellExperiment.
#'
#' Use it for bulk RNA-seq too: a `SingleCellExperiment` is a
#' `SummarizedExperiment`, so DESeq2 and other bulk tools accept it as it is.
#' A bulk column is named for its GSM. The submitter's own name for it, such
#' as the header of a series-level matrix, is kept in `colData()$label`.
#'
#' @param x A `seqout_matrix` from [seqout_matrix()], one GEO/ArrayExpress/GEA
#'   accession (`GSE*`, `GSM*`, `E-MTAB-*`, `E-GEAD-*`), or a `seqout_counts`
#'   tibble from [seqout_counts()].
#' @param sample Unit labels, sample accessions, tarball member IDs, a data
#'   frame from [seqout_units()] / [counts_samples()], or a function that
#'   filters the units table. `"first"` takes the first preferred unit. `NULL`
#'   reads every preferred unit and tarball member.
#' @param max_cells Cap on cells kept per unit, sampled at random. `NULL` keeps
#'   all cells.
#' @param assay_name Assay name. Defaults to `"counts"`.
#' @param multimodal Carry the other modalities as `altExp` entries.
#'   `FALSE` reads the preferred unit of each sample.
#' @param sample_metadata Join the study's sample record onto every cell, by the
#'   accession the cell came from. A column already in the cell metadata wins.
#'   The columns of a series-level matrix are matched to GSMs by the sample
#'   title, description or a characteristic. Without a one-to-one match the
#'   join is skipped with a warning.
#' @param fragments Download ATAC fragments files for the selected samples and
#'   record them in `S4Vectors::metadata(sce)$fragments`, each with a
#'   `.tbi` index (see [seqout_fragments()]). When `FALSE` (the default), any
#'   deposited fragments files are still listed there without a download.
#' @param progress Show download and read progress. `FALSE` suppresses it.
#' @param ... Passed to [SingleCellExperiment::SingleCellExperiment()].
#' @param genes Keep only these features (RNA assay), named by row name or by
#'   any text column of `var`. See [seqout_matrix()].
#' @param gene_names Name the RNA features by gene name, where the row names
#'   are Ensembl gene identifiers. The names come from the files. When the
#'   files give none, they come from [seqout_gene_names()] if the genevintage
#'   package is installed. An identifier with no name is kept.
#' @param seed Integer seed for `max_cells` subsampling without changing the
#'   caller's RNG state. `NULL` uses the current RNG state.
#' @param skip_failed Skip a unit that fails to read, with a warning. By
#'   default the read stops and names each failed unit and its cache path.
#' @param annotated_only Keep only the cells that a deposited cell-level table
#'   names. Use it on unfiltered droplet matrices.
#' @param con A `seqout_connection`, used when `x` is an accession. Defaults
#'   to the shared connection. An `E-*` accession needs a REST connection.
#'
#' @return A `SingleCellExperiment` object. For two or more
#'   units, `S4Vectors::metadata(sce)$seqout_combine_report` holds the
#'   [seqout_combine_audit()] report.
#'
#' @seealso [seqout_seurat()], [seqout_matrix()], [matrices()] and
#'   [seqout_combine_audit()].
#'
#' @export
#' @examples
#' \dontrun{
#' sce <- Seqout2SCE("GSM8994520")
#'
#' sce <- Seqout2SCE("GSE297547", sample = "GSM8994520")
#' counts <- SeqoutListCounts("GSE297547")
#' sce <- Seqout2SCE(counts, sample = "GSM8994520")
#' }
seqout_sce <- function(x, assay_name = "counts", sample = NULL, max_cells = NULL,
                       multimodal = TRUE, sample_metadata = TRUE,
                       fragments = FALSE, progress = NULL, ...,
                       genes = NULL, gene_names = TRUE, seed = NULL,
                       skip_failed = FALSE, annotated_only = FALSE,
                       con = .con()) {
  .need("SingleCellExperiment", "Converting to a SingleCellExperiment", repo = "bioc")
  if (!rlang::is_string(assay_name)) {
    cli::cli_abort("{.arg assay_name} must be one name.")
  }
  inp <- .with_seed(seed, .converter_input(
    x, sample, max_cells, multimodal, sample_metadata,
    fragments = fragments, progress = progress, genes = genes,
    gene_names = gene_names, skip_failed = skip_failed,
    annotated_only = annotated_only, con = con
  ))
  sce <- .sce_multimodal(inp$mods, assay_name = assay_name, ...)
  meta <- methods::slot(sce, "metadata")
  if (!is.null(inp$fragments) && nrow(inp$fragments) > 0L) {
    meta$fragments <- inp$fragments
  }
  slots <- .audit_slots(inp)
  meta[names(slots)] <- slots
  methods::slot(sce, "metadata") <- meta
  sce
}

#' Read counts with aligned sample and feature tables
#'
#' Binds the units of a study into one genes-by-samples matrix, for
#' `DESeq2::DESeqDataSetFromMatrix()`, `edgeR::DGEList()` or `limma::voom()`.
#'
#' @param x A `seqout_matrix` from [seqout_matrix()], one GEO/ArrayExpress/GEA
#'   accession (`GSE*`, `GSM*`, `E-MTAB-*`, `E-GEAD-*`), or a `seqout_counts`
#'   tibble from [seqout_counts()].
#' @param sample Unit labels, sample accessions, tarball member IDs, a data
#'   frame from [seqout_units()] / [counts_samples()], or a function that
#'   filters the units table. `"first"` takes the first preferred unit. `NULL`
#'   reads every preferred unit and tarball member.
#' @param max_cells Cap on columns kept per unit, sampled at random. `NULL`
#'   keeps all.
#' @param sample_metadata Join the study's sample record onto `metadata`.
#' @param genes Keep only these features, named by row name or by any text
#'   column of `var`.
#' @param gene_names Name features by gene symbol where row names are Ensembl
#'   IDs. [seqout_gene_report()] reads the record of the renaming.
#' @param join `"inner"` keeps the shared features. `"outer"` keeps the union
#'   and fills the gaps with zero.
#' @param min_counts Drop features with `rowSums(counts) < min_counts`.
#' @param integer Return a dense integer matrix, and stop on negative,
#'   fractional or non-finite values. `FALSE` keeps sparse storage.
#' @param round_counts Round fractional expected counts (RSEM, Salmon) to
#'   integers. Implies `integer = TRUE`.
#' @param progress Show download and read progress. `FALSE` suppresses it.
#' @param seed Integer seed for `max_cells` subsampling without changing the
#'   caller's RNG state. `NULL` uses the current RNG state.
#' @param skip_failed Skip a unit that fails to read, with a warning. By
#'   default the read stops and names each failed unit and its cache path.
#' @param annotated_only Keep only the cells that a deposited cell-level table
#'   names.
#' @param con A `seqout_connection`, used when `x` is an accession. Defaults
#'   to the shared connection.
#'
#' @return A `seqout_count_data` list with elements:
#'   - `counts`: genes-by-samples matrix.
#'   - `metadata`: `data.frame`, one row per column of `counts`.
#'   - `features`: `data.frame`, one row per row of `counts`, with the original
#'     `gene_id`.
#'   - `kind`: `"bulk"`, `"single_cell"` or `"unknown"`.
#'   - `gene_provenance`: see [seqout_gene_report()].
#'   - `combine_report`: see [seqout_combine_audit()]. `NULL` for one unit.
#'
#' @seealso [seqout_sce()], [seqout_seurat()], [seqout_gene_report()], and
#'   [seqout_combine_audit()].
#'
#' @export
#' @examples
#' \dontrun{
#' dat <- SeqoutCountData("GSE135251", min_counts = 10, integer = TRUE)
#' head(dat$metadata)
#' SeqoutGeneReport(dat, per_sample = TRUE)
#' }
seqout_count_data <- function(x, sample = NULL, max_cells = NULL,
                              sample_metadata = TRUE, genes = NULL,
                              gene_names = TRUE, join = c("inner", "outer"),
                              min_counts = NULL, integer = FALSE,
                              round_counts = FALSE, progress = NULL,
                              seed = NULL, skip_failed = FALSE,
                              annotated_only = FALSE, con = .con()) {
  join <- match.arg(join)
  .check_min_counts(min_counts)
  inp <- .with_seed(seed, .converter_input(
    x, sample,
    max_cells = max_cells, multimodal = FALSE,
    sample_metadata = sample_metadata, fragments = FALSE,
    progress = progress, genes = genes, gene_names = gene_names,
    join = join, skip_failed = skip_failed,
    annotated_only = annotated_only, con = con
  ))
  m <- inp$mods[[1]]
  cts <- m$X
  if (is.null(colnames(cts))) {
    colnames(cts) <- paste0("sample", seq_len(ncol(cts)))
  }
  if (is.null(rownames(cts))) {
    rownames(cts) <- paste0("gene", seq_len(nrow(cts)))
  }

  var_df <- if (is.data.frame(m$var) && nrow(m$var) == nrow(cts)) {
    m$var
  } else {
    data.frame(row.names = rownames(cts), stringsAsFactors = FALSE)
  }
  rownames(var_df) <- rownames(cts)

  col_data <- if (is.data.frame(m$obs) && nrow(m$obs) == ncol(cts)) {
    m$obs
  } else {
    data.frame(sample = colnames(cts), row.names = colnames(cts), stringsAsFactors = FALSE)
  }
  rownames(col_data) <- colnames(cts)
  if (ncol(col_data) == 0L) {
    col_data$sample <- colnames(cts)
  }

  out <- structure(
    list(
      counts = cts,
      metadata = col_data,
      features = var_df,
      kind = m$kind %||% "unknown",
      gene_provenance = inp$gene_provenance,
      gene_annotation = inp$gene_annotation,
      combine_report = inp$combine_report
    ),
    class = c("seqout_count_data", "list")
  )
  .refine_count_data(out, min_counts, isTRUE(integer) || isTRUE(round_counts), round_counts)
}

#' @export
print.seqout_count_data <- function(x, ...) {
  dims <- dim(x$counts)
  storage <- if (methods::is(x$counts, "sparseMatrix")) {
    "sparse matrix"
  } else {
    paste(typeof(x$counts), "matrix")
  }
  cli::cli_inform(.cli_escape(c(
    sprintf("<seqout_count_data> (%s; %d features x %d observations, %s)", x$kind, dims[1], dims[2], storage),
    "i" = sprintf("$counts: %d x %d | $metadata: %d col(s) | $features: %d col(s)", dims[1], dims[2], ncol(x$metadata), ncol(x$features))
  )))
  invisible(x)
}

.check_count_values <- function(cts, what) {
  if (any(!is.finite(cts))) {
    cli::cli_abort("{what} requires finite non-negative values; matrix contains NA or non-finite values.")
  }
  if (any(cts < 0)) {
    cli::cli_abort(c(
      "{what} requires non-negative values; matrix contains negative values.",
      i = "Negative entries indicate scaled or log-transformed expression rather than raw counts."
    ))
  }
}

.integer_counts <- function(cts, round_counts) {
  .check_count_values(cts, "An integer matrix")
  if (any(abs(cts - round(cts)) > 1e-6)) {
    if (!isTRUE(round_counts)) {
      cli::cli_abort(c(
        "Expected integer counts, but the matrix contains fractional values.",
        i = "If these are expected counts (e.g. RSEM/Salmon), pass {.code round_counts = TRUE}.",
        i = "Do not pass normalized values (TPM, FPKM, CPM, log-counts) as integer counts."
      ))
    }
    cli::cli_inform("Rounding fractional counts to integers (`round_counts = TRUE`).")
    cts <- round(cts)
  }
  storage.mode(cts) <- "integer"
  cts
}

#' @noRd
.check_min_counts <- function(min_counts) {
  if (!is.null(min_counts) &&
    (!is.numeric(min_counts) || length(min_counts) != 1L || is.na(min_counts) || min_counts < 0)) {
    cli::cli_abort("{.arg min_counts} must be a single non-negative number.")
  }
}

#' Convert counts to integer, then drop features with a low total
#' @noRd
.refine_count_data <- function(dat, min_counts, integer, round_counts) {
  .check_min_counts(min_counts)
  if (integer) {
    dat$counts <- .integer_counts(as.matrix(dat$counts), round_counts)
  }
  if (!is.null(min_counts)) {
    cts <- dat$counts
    totals <- if (methods::is(cts, "Matrix")) Matrix::rowSums(cts, na.rm = TRUE) else rowSums(cts, na.rm = TRUE)
    keep <- totals >= min_counts
    if (!any(keep)) {
      cli::cli_abort("No features pass {.code min_counts = {min_counts}}.")
    }
    dat$counts <- cts[keep, , drop = FALSE]
    dat$features <- dat$features[keep, , drop = FALSE]
  }
  dat
}

.audit_slots <- function(x) {
  Filter(Negate(is.null), list(
    seqout_combine_report = x$combine_report,
    seqout_gene_provenance = x$gene_provenance,
    gene_annotation = x$gene_annotation
  ))
}

#' Convert counts to a DESeqDataSet for DESeq2
#'
#' Wraps [seqout_count_data()] with `integer = TRUE`. Requires DESeq2. The
#' default design is `~ 1`: set yours with `DESeq2::design(dds) <- ~ condition`.
#'
#' @inheritParams seqout_count_data
#' @param design A model formula (default `~ 1`) or design matrix passed to
#'   [DESeq2::DESeqDataSetFromMatrix()].
#' @param ... Passed to [DESeq2::DESeqDataSetFromMatrix()].
#'
#' @return A `DESeqDataSet`. `@metadata` holds `seqout_gene_provenance` and,
#'   for two or more units, `seqout_combine_report`.
#'
#' @seealso [seqout_count_data()], [seqout_edger()], [seqout_sce()], and
#'   [seqout_gene_report()].
#'
#' @export
#' @examples
#' \dontrun{
#' dds <- Seqout2DESeq2("GSE135251", min_counts = 10)
#' SeqoutGeneReport(dds, per_sample = TRUE)
#' }
seqout_deseq2 <- function(x, design = ~1, sample = NULL,
                          sample_metadata = TRUE, genes = NULL,
                          gene_names = TRUE, join = c("inner", "outer"),
                          min_counts = NULL, round_counts = FALSE,
                          progress = NULL, skip_failed = FALSE,
                          annotated_only = FALSE, ..., con = .con()) {
  .need("DESeq2", "Converting to a DESeqDataSet", repo = "bioc")
  if (!inherits(design, "formula") && !is.matrix(design)) {
    cli::cli_abort("{.arg design} must be a formula (e.g. {.code ~ 1} or {.code ~ condition}) or a model matrix.")
  }
  dat <- if (inherits(x, "seqout_count_data")) {
    .refine_count_data(x, min_counts, TRUE, round_counts)
  } else {
    seqout_count_data(
      x,
      sample = sample, sample_metadata = sample_metadata,
      genes = genes, gene_names = gene_names, join = match.arg(join),
      min_counts = min_counts, integer = TRUE, round_counts = round_counts,
      progress = progress, skip_failed = skip_failed,
      annotated_only = annotated_only, con = con
    )
  }

  dds <- DESeq2::DESeqDataSetFromMatrix(
    countData = dat$counts, colData = dat$metadata, design = design, ...
  )
  if (is.data.frame(dat$features) && ncol(dat$features) > 0L &&
    nrow(dat$features) == nrow(dds) &&
    requireNamespace("SummarizedExperiment", quietly = TRUE)) {
    SummarizedExperiment::rowData(dds) <- dat$features
  }
  meta <- methods::slot(dds, "metadata")
  slots <- .audit_slots(dat)
  meta[names(slots)] <- slots
  methods::slot(dds, "metadata") <- meta
  dds
}

#' Convert counts to a DGEList for edgeR
#'
#' Wraps [seqout_count_data()]. Requires edgeR. Fractional expected counts
#' (RSEM, Salmon) are kept, and negative or non-finite values are an error.
#'
#' @inheritParams seqout_count_data
#' @param group Sample groups for [edgeR::DGEList()]: `NULL`, the name of a
#'   column in `metadata`, or a vector of length `ncol(counts)`.
#' @param ... Passed to [edgeR::DGEList()].
#'
#' @return A `DGEList` with `seqout_gene_provenance` and, for two or more
#'   units, `seqout_combine_report`.
#'
#' @seealso [seqout_count_data()], [seqout_deseq2()], [seqout_sce()], and
#'   [seqout_gene_report()].
#'
#' @export
#' @examples
#' \dontrun{
#' y <- Seqout2EdgeR("GSE135251", min_counts = 10)
#' SeqoutGeneReport(y, per_sample = TRUE)
#' }
seqout_edger <- function(x, group = NULL, sample = NULL,
                         sample_metadata = TRUE, genes = NULL,
                         gene_names = TRUE, join = c("inner", "outer"),
                         min_counts = NULL, round_counts = FALSE,
                         progress = NULL, skip_failed = FALSE,
                         annotated_only = FALSE, ..., con = .con()) {
  .need("edgeR", "Converting to a DGEList", repo = "bioc")
  dat <- if (inherits(x, "seqout_count_data")) {
    .refine_count_data(x, min_counts, isTRUE(round_counts), round_counts)
  } else {
    seqout_count_data(
      x,
      sample = sample, sample_metadata = sample_metadata,
      genes = genes, gene_names = gene_names, join = match.arg(join),
      min_counts = min_counts, integer = FALSE, round_counts = round_counts,
      progress = progress, skip_failed = skip_failed,
      annotated_only = annotated_only, con = con
    )
  }
  cts <- as.matrix(dat$counts)
  .check_count_values(cts, "edgeR")
  samps <- dat$metadata
  grp_vec <- group
  if (rlang::is_string(group) && group %in% names(samps)) {
    grp_vec <- samps[[group]]
    if (identical(group, "group")) {
      grp_vec <- NULL
    } else if ("group" %in% names(samps)) {
      samps$group <- NULL
    }
  } else if (!is.null(group) && length(group) != ncol(cts)) {
    cli::cli_abort(
      "{.arg group} must be NULL, a column name in metadata, or a vector of length {ncol(cts)}."
    )
  } else if (!is.null(group) && "group" %in% names(samps)) {
    samps$group <- NULL
  }
  gene_df <- if (is.data.frame(dat$features) && ncol(dat$features) > 0L) dat$features else NULL
  y <- edgeR::DGEList(
    counts = cts, samples = samps, genes = gene_df, group = grp_vec, ...
  )
  slots <- .audit_slots(dat)
  for (nm in names(slots)) y[[nm]] <- slots[[nm]]
  y
}

#' @noRd
.as_seqout_matrix <- function(x, sample = NULL, max_cells = NULL,
                              genes = NULL, sample_metadata = FALSE,
                              skip_failed = FALSE, annotated_only = FALSE,
                              con = .con()) {
  if (inherits(x, "seqout_matrix")) {
    return(.keep_genes(x, genes))
  }
  if (inherits(x, "seqout_counts")) {
    return(.counts_as_seqout_matrix(
      x,
      sample = sample, max_cells = max_cells, genes = genes,
      sample_metadata = sample_metadata, skip_failed = skip_failed,
      annotated_only = annotated_only
    ))
  }
  if (!rlang::is_string(x)) {
    cli::cli_abort(
      "{.arg x} must be a {.cls seqout_matrix}, a {.cls seqout_counts} table, or one GEO/ArrayExpress/GEA accession."
    )
  }
  acc <- toupper(trimws(x))
  if (!.in_archive(acc, .geo_archives)) {
    cli::cli_abort(c(
      "{.val {acc}} is not a GEO, ArrayExpress or GEA accession.",
      i = "Pass a {.cls seqout_matrix} or a {.cls seqout_counts} table."
    ))
  }
  counts <- seqout_counts(acc, con = con)
  if (!startsWith(acc, "GSM") || !is.null(sample) || !is.null(max_cells)) {
    return(.counts_as_seqout_matrix(
      counts,
      sample = sample, max_cells = max_cells, genes = genes,
      sample_metadata = sample_metadata, skip_failed = skip_failed,
      annotated_only = annotated_only
    ))
  }
  units <- counts[counts$preferred, , drop = FALSE]
  if (nrow(units) == 0) {
    cli::cli_abort(c(
      "{acc} ships no supplementary file that seqout can read as a matrix.",
      i = "{.code SeqoutCounts(\"{acc}\")} lists what it does ship."
    ))
  }
  if (nrow(units) > 1) {
    cli::cli_abort(c(
      "{acc} ships {nrow(units)} matrices, so there is no single one to convert.",
      i = "Pick one with {.fn seqout_matrix}, then pass that."
    ))
  }
  seqout_matrix(counts, genes = genes, sample_metadata = sample_metadata, annotated_only = annotated_only)
}

#' @noRd
.counts_as_seqout_matrix <- function(counts, sample = NULL, max_cells = NULL,
                                     genes = NULL, sample_metadata = FALSE,
                                     join = "inner", skip_failed = FALSE,
                                     annotated_only = FALSE) {
  .check_counts(counts)
  .units_as_seqout_matrix(
    counts, .select_units(counts, sample, skip_failed),
    max_cells = max_cells, genes = genes,
    sample_metadata = sample_metadata, join = join,
    skip_failed = skip_failed, annotated_only = annotated_only
  )
}

#' Read the selected units and bind them into one matrix
#' @noRd
.units_as_seqout_matrix <- function(counts, units, max_cells = NULL, genes = NULL,
                                    sample_metadata = FALSE, join = "inner",
                                    skip_failed = FALSE,
                                    annotated_only = FALSE) {
  accession <- .handle(counts)$accession
  if (length(units) == 0) {
    cli::cli_abort(c(
      "{accession} has no selected count-matrix units.",
      i = "Inspect the table from {.fn seqout_counts}."
    ))
  }
  if ((startsWith(accession, "GSE") || length(units) > 1) && .effective_progress(counts)) {
    cli::cli_inform(
      "Reading {length(units)} count-matrix unit{?s} for {accession}."
    )
  }
  max_cells <- .check_max_cells(max_cells)
  # a cap on each unit at read keeps one whole unit in memory, not all
  mats <- .read_selected(
    counts, units,
    genes = genes, stream_cap = max_cells,
    skip_failed = skip_failed, annotated_only = annotated_only
  )
  failed_units <- attr(mats, "failed_units", exact = TRUE)
  if (length(mats) == 0) {
    cli::cli_abort("{accession}: no selected units could be read.")
  }
  # before the bind, so the audit sees GEO and sidecar columns
  if (isTRUE(sample_metadata) && (length(mats) > 1L || length(failed_units) > 0L)) {
    rows <- .sample_rows_or_null(counts)
    if (!is.null(rows) && nrow(rows) > 0L) {
      mats <- lapply(mats, function(m) {
        .attach_sample_metadata(.fill_sample(m), counts, rows)
      })
    }
  }
  # lone series unit keeps its header ids for .columns_to_gsm
  lone_series <- length(mats) == 1L && is.na(mats[[1]]$sample %||% NA_character_)
  .bind_units(
    mats,
    max_cells = max_cells, join = join, keep_names = lone_series,
    audit = length(mats) >= 2L || length(failed_units) > 0L,
    failed_units = failed_units
  )
}

#' Bind counts matrices across samples
#'
#' `join = "inner"`, the default, keeps the features common to every matrix and
#' warns when that drops any. Peak-by-cell matrices called per sample rarely
#' share a feature space, so the difference can be large.
#'
#' `join = "outer"` keeps the union and fills absent features with zero.
#' A zero there means "not in this matrix", not "measured as zero".
#'
#' Dense and sparse inputs can be mixed. Dense outer joins over 5e7
#' elements use sparse storage to bound memory when features barely overlap.
#'
#' @param x A list of `seqout_matrix` objects, as [matrices()] returns.
#' @param labels Column-name prefix per matrix. Defaults to the list names.
#' @param max_cells Cap on columns kept per matrix, sampled at random. `NULL`
#'   keeps all. Set a seed for reproducibility.
#' @param strict Stop rather than warn when the feature sets differ. Ignored
#'   for `join = "outer"`, which drops nothing.
#' @param join `"inner"` for the shared features, `"outer"` for the union with
#'   absent features zero-filled.
#' @inheritParams seqout_matrix
#'
#' @return A matrix, dgCMatrix if the inputs were sparse.
#'
#' @examples
#' \dontrun{
#' # downloads two count files from NCBI GEO
#' counts <- SeqoutListCounts("GSE135251", cache_dir = tempdir())
#' picked <- c("GSM3998167", "GSM3998168")
#' merged <- BindCounts(Matrices(counts, sample = picked), labels = picked)
#' }
#'
#' @export
bind_counts <- function(x, labels = NULL, max_cells = NULL, strict = FALSE,
                        join = c("inner", "outer"), seed = NULL) {
  .with_seed(seed, .bind_units(
    x,
    labels = labels, max_cells = max_cells, strict = strict,
    join = match.arg(join)
  ))$X
}


#' Warn, or stop, when an inner join drops features
#'
#' Peak-by-cell matrices called per sample rarely share a feature space, and
#' a bind on the intersection discards the difference in silence.
#' @noRd
.check_features <- function(labels, features, shared, strict = FALSE) {
  dropped <- lengths(features) - length(shared)
  if (all(dropped == 0)) {
    return(invisible(NULL))
  }
  worst <- order(dropped, decreasing = TRUE)[seq_len(min(3L, length(dropped)))]
  worst <- worst[dropped[worst] > 0]
  detail <- paste0(labels[worst], " loses ", dropped[worst])
  msg <- c(
    "The {length(features)} matrices do not share a feature space.",
    i = "{length(shared)} feature{?s} {?is/are} common to all; binding on them drops up to {max(dropped)} per matrix.",
    i = "{detail}"
  )
  if (isTRUE(strict)) {
    cli::cli_abort(msg)
  }
  cli::cli_warn(c(msg, i = "Pass {.code strict = TRUE} to make this an error."))
}


# Store large zero-padded unions sparsely to bound memory use.
.dense_element_limit <- 5e7

#' Whether the bound matrix has to be built sparse to fit
#'
#' Sparse inputs stay sparse. Dense outer joins can require sparse storage
#' when feature sets barely overlap.
#' @noRd
.bind_needs_sparse <- function(Xs, genes, n_cells, complete) {
  if (length(genes) > .Machine$integer.max) {
    cli::cli_abort(c(
      "The union of features has {length(genes)} rows, more than a matrix can hold.",
      i = 'Bind fewer units, or use {.code join = "inner"}.'
    ))
  }
  if (all(vapply(Xs, function(X) methods::is(X, "sparseMatrix"), logical(1)))) {
    return(FALSE)
  }
  if (all(complete)) {
    return(FALSE)
  }
  as.numeric(length(genes)) * as.numeric(n_cells) > .dense_element_limit
}

#' Reindex a matrix onto a feature set and fill absent rows with zero
#'
#' Absent features need new rows. Zero fills preserve column sums.
#' @noRd
.align_rows <- function(X, genes, complete, sparse = FALSE) {
  if (isTRUE(complete)) {
    if (identical(rownames(X), genes)) {
      return(X)
    }
    return(X[genes, , drop = FALSE])
  }
  if (isTRUE(sparse) && !methods::is(X, "sparseMatrix")) {
    .need("Matrix", "Binding on the union of features")
    X <- methods::as(Matrix::Matrix(X, sparse = TRUE), "CsparseMatrix")
  }
  if (methods::is(X, "sparseMatrix")) {
    map <- match(rownames(X), genes)
    # rows still in order: reuse @p, no triplet expansion or re-sort
    if (inherits(X, "CsparseMatrix") && inherits(X, "dMatrix") &&
      !anyNA(map) && !is.unsorted(map, strictly = TRUE)) {
      return(Matrix::sparseMatrix(
        i = map[X@i + 1L], p = X@p, x = X@x,
        dims = c(length(genes), ncol(X)),
        dimnames = list(genes, colnames(X)), index1 = TRUE, repr = "C"
      ))
    }
    tr <- methods::as(X, "TsparseMatrix")
    keep <- !is.na(map[tr@i + 1L])
    return(Matrix::sparseMatrix(
      i = map[tr@i + 1L][keep], j = tr@j[keep] + 1L, x = tr@x[keep],
      dims = c(length(genes), ncol(X)),
      dimnames = list(genes, colnames(X)), repr = "C"
    ))
  }
  out <- matrix(vector(typeof(X), 1L),
    nrow = length(genes), ncol = ncol(X),
    dimnames = list(genes, colnames(X))
  )
  i <- match(genes, rownames(X))
  keep <- !is.na(i)
  out[keep, ] <- X[i[keep], , drop = FALSE]
  out
}

#' Bind matrices into one `seqout_matrix`
#'
#' `label` names the `obs` column that says which matrix a cell came from.
#' `"sample"` holds the sample accession of a matrix that has one and its
#' label otherwise. Any other column holds the labels as given.
#' @noRd
.bind_units <- function(x, labels = NULL, max_cells = NULL, strict = FALSE,
                        join = c("inner", "outer"), keep_names = FALSE,
                        label = "sample", audit = FALSE, failed_units = NULL) {
  join <- match.arg(join)
  if (!rlang::is_string(label) || !nzchar(label)) {
    cli::cli_abort("{.arg label} must be one column name.")
  }
  if (!is.list(x) || length(x) == 0) {
    cli::cli_abort("{.arg x} must be a non-empty list of {.cls seqout_matrix} objects.")
  }
  x <- lapply(x, .check_seqout_matrix)
  Xs <- lapply(x, function(m) m$X)
  features <- lapply(Xs, rownames)
  given <- .bind_labels(x, labels)
  # the sample accession is the prefix that lets modalities line up by cell
  labels <- vapply(seq_along(x), function(i) .unit_sample_label(x[[i]], given[i]), character(1))
  # before the empty-intersection abort; the audit explains it
  run_audit <- isTRUE(audit) && (length(x) >= 2L || length(failed_units) > 0L)
  combine_report <- NULL
  if (run_audit) {
    audit_labels <- if (identical(label, "sample")) labels else given
    combine_report <- .build_combine_report(
      x,
      labels = audit_labels, join = join, failed_units = failed_units
    )
    .emit_combine_report(
      combine_report,
      include_feature_drop_detail = !isTRUE(strict)
    )
  } else if (length(x) == 1L && !is.null(x[[1]]$combine_report)) {
    combine_report <- x[[1]]$combine_report
  }
  # before the rename overwrites the original ids
  prov_labels <- if (identical(label, "sample")) labels else given
  gene_provenance <- .init_gene_provenance(x, prov_labels)
  if (!is.null(combine_report)) {
    combine_report$features$gene_provenance <- gene_provenance
  }

  genes <- Reduce(if (join == "outer") union else intersect, features)
  if (length(genes) == 0) {
    cli::cli_abort(c(
      "The {length(Xs)} matrices share no features.",
      i = 'Pass {.code join = "outer"} to keep the union instead.'
    ))
  }
  if (join == "inner" && (!run_audit || isTRUE(strict))) {
    .check_features(labels, features, genes, strict = strict)
  }
  max_cells <- .check_max_cells(max_cells)
  n_cells <- sum(vapply(
    Xs, function(X) min(ncol(X), max_cells %||% ncol(X)), numeric(1)
  ))
  # one hash of genes per unit, shared by the storage decision and the reindex
  complete <- vapply(Xs, function(X) all(genes %in% rownames(X)), logical(1))
  as_sparse <- .bind_needs_sparse(Xs, genes, n_cells, complete)
  if (as_sparse) {
    cli::cli_inform(c(
      "Binding {length(genes)} features x {n_cells} cells as a sparse matrix.",
      i = "A dense one would allocate {format(as.numeric(length(genes)) * n_cells, big.mark = ',', scientific = FALSE)} elements, nearly all of them zero."
    ))
  }
  obs_cols <- unique(unlist(lapply(x, function(m) names(m$obs)), use.names = FALSE))
  sample_labels <- labels
  # only the sample column is about a matrix's own accession
  keys <- if (identical(label, "sample")) sample_labels else given
  # keep a deposited "sample" column when it differs from the unit keys
  kept <- NULL
  if (label %in% obs_cols) {
    differs <- any(vapply(seq_along(x), function(k) {
      ob <- x[[k]]$obs
      if (!is.data.frame(ob) || !(label %in% names(ob))) {
        return(FALSE)
      }
      v <- as.character(ob[[label]])
      v <- v[!is.na(v) & nzchar(v)]
      length(v) > 0L && any(v != keys[k])
    }, logical(1)))
    if (differs) {
      kept <- make.unique(c(obs_cols, paste0(label, "_orig")))[length(obs_cols) + 1L]
      cli::cli_warn("A unit names an {.field obs} column {.field {label}}; it is kept as {.field {kept}}.")
      obs_cols[obs_cols == label] <- kept
    } else {
      obs_cols <- setdiff(obs_cols, label)
    }
  }

  parts <- Map(function(m, prefix, key, whole) {
    X <- m$X
    i <- if (!is.null(max_cells) && ncol(X) > max_cells) {
      sort(sample.int(ncol(X), max_cells))
    } else {
      seq_len(ncol(X))
    }
    cell_names <- colnames(X)
    if (is.null(cell_names)) {
      cell_names <- as.character(seq_len(ncol(X)))
    }
    obs <- .unit_obs(m, ncol(X), cell_names)
    obs <- obs[i, , drop = FALSE]
    if (!is.null(kept) && label %in% names(obs)) {
      names(obs)[names(obs) == label] <- kept
    } else if (is.null(kept) && label %in% names(obs)) {
      obs[[label]] <- NULL
    }
    for (nm in setdiff(obs_cols, names(obs))) {
      obs[[nm]] <- NA
    }
    if (length(obs_cols) > 0) {
      obs <- obs[obs_cols]
    }
    obs[[label]] <- key

    # a subset of an unsubsampled matrix copies it for nothing
    if (length(i) < ncol(X)) {
      X <- X[, i, drop = FALSE]
    }
    X <- .align_rows(X, genes, complete = whole, sparse = as_sparse)
    named <- cell_names[i]
    # already prefixed with the sample
    new_names <- if (keep_names) {
      named
    } else {
      ifelse(named == prefix | startsWith(named, paste0(prefix, "_")), named, paste0(prefix, "_", named))
    }
    colnames(X) <- new_names
    rownames(obs) <- new_names
    list(X = X, obs = obs)
  }, x, labels, keys, complete)

  X <- do.call(cbind, lapply(parts, function(p) p$X))
  obs <- do.call(rbind, unname(lapply(parts, function(p) p$obs)))
  # an unmeasured antibody arrives as an all-NA row, which nulls any column sum
  blank <- .all_na_rows(X)
  if (blank > 0) {
    cli::cli_warn(c(
      "{blank} of {nrow(X)} features are NA in every cell.",
      i = "Per-cell totals over them are NA; drop them before normalising."
    ))
  }
  if (anyDuplicated(colnames(X))) {
    fixed <- make.unique(colnames(X), sep = "_")
    colnames(X) <- fixed
    rownames(obs) <- fixed
  }

  merged_spatial <- list()
  merged_images <- list()
  for (i in seq_along(x)) {
    sd <- x[[i]]$spatial_dirs
    if (is.list(sd) && length(sd) > 0L) {
      names(sd) <- rep(sample_labels[i], length(sd))
      merged_spatial <- c(merged_spatial, sd)
    }
    si <- x[[i]]$spatial_images
    if (is.list(si) && length(si) > 0L) {
      names(si) <- rep(sample_labels[i], length(si))
      merged_images <- c(merged_images, si)
    }
  }

  structure(
    list(
      X = X, obs = obs, var = .bind_var(x, genes),
      kind = .bind_kind(x), evidence = "bound from count-matrix units",
      fmt = paste(unique(vapply(x, function(m) m$fmt %||% NA_character_, character(1))),
        collapse = ", "
      ),
      accession = paste(unique(sample_labels), collapse = ", "),
      source = paste(unique(vapply(x, function(m) m$source %||% "", character(1))),
        collapse = ", "
      ),
      spatial_dirs = if (length(merged_spatial) > 0L) merged_spatial,
      spatial_images = if (length(merged_images) > 0L) merged_images,
      combine_report = combine_report,
      gene_provenance = gene_provenance
    ),
    class = "seqout_matrix"
  )
}

#' @noRd
.bind_labels <- function(x, labels = NULL) {
  labels <- labels %||% names(x)
  if (is.null(labels)) {
    labels <- seq_along(x)
  }
  if (length(labels) != length(x)) {
    cli::cli_abort("{.arg labels} must have one value per matrix.")
  }
  labels <- as.character(labels)
  blank <- is.na(labels) | !nzchar(labels)
  labels[blank] <- as.character(seq_along(labels)[blank])
  labels
}

#' @noRd
.unit_sample_label <- function(x, label) {
  sample <- x$sample %||% NA_character_
  if (length(sample) == 1L && !is.na(sample) && nzchar(sample)) {
    return(as.character(sample))
  }
  accession <- x$accession %||% NA_character_
  if (length(accession) == 1L && !is.na(accession) && startsWith(accession, "GSM")) {
    return(as.character(accession))
  }
  member_id <- x$member_id %||% NA_character_
  if (length(member_id) == 1L && !is.na(member_id) && nzchar(member_id)) {
    return(as.character(member_id))
  }
  as.character(label)
}

#' @noRd
.check_max_cells <- function(max_cells) {
  if (is.null(max_cells)) {
    return(NULL)
  }
  if (!is.numeric(max_cells) || length(max_cells) != 1L ||
    is.na(max_cells) || max_cells < 1 || max_cells != floor(max_cells)) {
    cli::cli_abort("{.arg max_cells} must be a positive integer or {.code NULL}.")
  }
  as.integer(max_cells)
}

#' @noRd
.unit_obs <- function(x, n_cells, cell_names) {
  obs <- x$obs
  if (!is.data.frame(obs) || nrow(obs) != n_cells) {
    return(data.frame(row.names = make.unique(cell_names)))
  }
  as.data.frame(obs, stringsAsFactors = FALSE, optional = TRUE)
}

#' Run an expression with a temporary RNG seed without altering global state
#' @noRd
.with_seed <- function(seed, code) {
  if (is.null(seed)) {
    return(force(code))
  }
  if (!is.numeric(seed) || length(seed) != 1L || is.na(seed) || seed != floor(seed)) {
    cli::cli_abort("{.arg seed} must be a single integer or {.code NULL}.")
  }
  seed <- as.integer(seed)
  env <- base::globalenv()
  had <- exists(".Random.seed", envir = env, inherits = FALSE)
  if (had) old <- get(".Random.seed", envir = env, inherits = FALSE)
  on.exit(
    {
      if (had) {
        assign(".Random.seed", old, envir = env)
      } else if (exists(".Random.seed", envir = env, inherits = FALSE)) {
        rm(list = ".Random.seed", envir = env)
      }
    },
    add = TRUE
  )
  set.seed(seed)
  force(code)
}

#' @noRd
.bind_var <- function(x, genes) {
  cols <- unique(unlist(
    lapply(x, function(m) if (is.data.frame(m$var)) names(m$var) else character(0)),
    use.names = FALSE
  ))
  out <- data.frame(row.names = genes)
  if (length(cols) == 0L) {
    return(out)
  }
  idx <- lapply(x, function(m) if (is.data.frame(m$var)) match(genes, rownames(m$var)))
  for (col in cols) {
    val <- NULL
    for (k in seq_along(x)) {
      var <- x[[k]]$var
      if (!is.data.frame(var) || !(col %in% names(var))) next
      v <- var[[col]][idx[[k]]]
      if (is.factor(v)) v <- as.character(v)
      if (is.null(val)) {
        val <- v
      } else {
        miss <- is.na(val)
        if (any(miss)) {
          if (typeof(val) != typeof(v)) {
            val <- as.character(val)
            v <- as.character(v)
          }
          val[miss] <- v[miss]
        }
      }
    }
    if (!is.null(val)) out[[col]] <- val
  }
  out
}

#' @noRd
.bind_kind <- function(x) {
  kinds <- unique(vapply(x, function(m) m$kind %||% NA_character_, character(1)))
  kinds <- kinds[!is.na(kinds)]
  if (length(kinds) == 1L) {
    return(kinds)
  }
  if ("single_cell" %in% kinds) {
    return("single_cell")
  }
  "unknown"
}

#' @noRd
.transpose <- function(X) {
  if (methods::is(X, "Matrix")) Matrix::t(X) else t(X)
}

#' @noRd
.check_seqout_matrix <- function(x) {
  if (!inherits(x, "seqout_matrix")) {
    cli::cli_abort("{.arg x} must be a {.cls seqout_matrix} (from {.fn seqout_matrix}).")
  }
  x
}


#' Read every preferred unit
#'
#' Downloads and reads the preferred unit of every sample, or the units that
#' `sample` names, into a list. A unit that fails to read stops the call
#' unless `skip_failed = TRUE`.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#' @param sample Unit labels, sample accessions, tarball member IDs, a data
#'   frame from [seqout_units()] / [counts_samples()], or a function that
#'   filters the units table. `NULL` reads every preferred unit and tarball
#'   member.
#' @param progress Show download progress. `NULL` inherits from `counts`.
#' @param skip_failed Skip a unit that fails to read, with a warning.
#' @inheritParams seqout_matrix
#'
#' @return A named list of `seqout_matrix` objects, keyed by unit label.
#'
#' @export
#' @examples
#' \dontrun{
#' # downloads two count files from NCBI GEO
#' counts <- SeqoutListCounts("GSE135251", cache_dir = tempdir())
#' mats <- Matrices(counts, sample = c("GSM3998167", "GSM3998168"))
#' names(mats)
#' }
matrices <- function(counts, sample = NULL, progress = NULL, genes = NULL,
                     max_cells = NULL, seed = NULL, sample_metadata = TRUE,
                     skip_failed = FALSE, annotated_only = FALSE) {
  .check_counts(counts)
  max_cells <- .check_max_cells(max_cells)
  counts <- .with_progress(counts, progress)
  .with_seed(seed, {
    mats <- .read_selected(
      counts, .select_units(counts, sample, skip_failed),
      genes = genes, stream_cap = max_cells,
      skip_failed = skip_failed, annotated_only = annotated_only
    )
    if (isTRUE(sample_metadata)) {
      failed_attr <- attr(mats, "failed_units", exact = TRUE)
      rows <- .sample_rows_or_null(counts)
      mats <- lapply(mats, function(m) {
        .attach_sample_metadata(.fill_sample(m), counts, rows)
      })
      if (length(failed_attr) > 0L) attr(mats, "failed_units") <- failed_attr
    }
    mats
  })
}

#' Download the units in one batch, then read them
#' @noRd
.read_selected <- function(counts, units, genes = NULL, stream_cap = NULL,
                           skip_failed = FALSE, annotated_only = FALSE) {
  .prefetch_units(counts, units, skip_failed = skip_failed)
  .read_units(
    counts, units,
    genes = genes, stream_cap = stream_cap,
    skip_failed = skip_failed, annotated_only = annotated_only
  )
}

#' Download every file the units need, in one batch
#' @noRd
.prefetch_units <- function(counts, units, skip_failed = FALSE) {
  urls <- unique(unlist(
    lapply(units, function(u) c(.unit_urls(u), .unit_spatial_urls(u))),
    use.names = FALSE
  ))
  if (length(urls) > 0) {
    if (isTRUE(skip_failed)) {
      tryCatch(
        .counts_download(counts, urls),
        error = function(e) {
          cli::cli_warn("Batch download encountered an error ({conditionMessage(e)}); checking individual units.")
          NULL
        }
      )
    } else {
      .counts_download(counts, urls)
    }
  }
  invisible(urls)
}

.unit_cache_paths <- function(counts, u) {
  urls <- vapply(u$files, function(f) f$url, character(1))
  .unit_paths(counts, urls)
}

.read_units <- function(counts, units, key = function(u) u$label, genes = NULL,
                        stream_cap = NULL, skip_failed = FALSE,
                        annotated_only = FALSE) {
  out <- list()
  failed <- list()
  for (u in units) {
    # subset here, so that no more than one whole unit is in memory
    m <- tryCatch(
      .keep_genes(
        .read_unit(counts, u, stream_cap = stream_cap, annotated_only = annotated_only),
        genes
      ),
      error = function(e) {
        failed[[length(failed) + 1L]] <<- list(
          unit = u$label,
          sample = u$sample %||% u$member_id %||% NA_character_,
          reason = conditionMessage(e),
          paths = .unit_cache_paths(counts, u)
        )
        NULL
      }
    )
    if (!is.null(m)) out[[key(u)]] <- m
  }
  if (length(failed) > 0L) {
    bullets <- stats::setNames(
      vapply(failed, function(f) {
        p_str <- if (length(f$paths) > 0L) paste(f$paths, collapse = ", ") else "unknown"
        sprintf("%s: %s (cache: %s)", f$unit, f$reason, p_str)
      }, character(1)),
      rep("x", length(failed))
    )
    if (!isTRUE(skip_failed)) {
      cli::cli_abort(.cli_escape(c(
        sprintf(
          "Refusing partial cohort assembly: %d of %d unit(s) failed to read.",
          length(failed), length(units)
        ),
        bullets,
        i = "Delete the corrupted file(s) from cache and retry, or pass `skip_failed = TRUE` to skip unreadable units."
      )))
    }
    cli::cli_warn(.cli_escape(c(
      sprintf(
        "Skipping %d of %d unreadable unit(s) (`skip_failed = TRUE`):",
        length(failed), length(units)
      ),
      bullets
    )))
    attr(out, "failed_units") <- failed
  }
  out
}

#' Resolve `sample` when passed as a data.frame or filter function
#' @noRd
.resolve_sample_arg <- function(counts, sample) {
  if (is.null(sample)) {
    return(NULL)
  }
  if (is.function(sample)) {
    tbl <- seqout_units(counts, preferred_only = TRUE, expand_tar = TRUE)
    res <- sample(tbl)
    if (is.logical(res)) {
      if (length(res) != nrow(tbl)) {
        cli::cli_abort("A {.arg sample} filter function returning a logical vector must have length {nrow(tbl)}, not {length(res)}.")
      }
      picked <- tbl$unit[!is.na(res) & res]
      if (length(picked) == 0L) {
        cli::cli_abort("The {.arg sample} filter matched 0 units.")
      }
      return(as.character(picked))
    }
    if (is.data.frame(res)) {
      return(.resolve_sample_arg(counts, res))
    }
    res <- as.character(res)
    if (length(res) == 0L) {
      cli::cli_abort("The {.arg sample} filter matched 0 units.")
    }
    return(res)
  }
  if (is.data.frame(sample)) {
    if (nrow(sample) == 0L) {
      cli::cli_abort("The {.arg sample} data frame has 0 rows; nothing to read.")
    }
    col <- intersect(c("unit", "sample", "Sample"), names(sample))
    vals <- if (length(col) > 0L) sample[[col[1]]] else sample[[1]]
    vals <- as.character(vals)
    vals <- vals[!is.na(vals) & nzchar(trimws(vals))]
    if (length(vals) == 0L) {
      cli::cli_abort("The {.arg sample} data frame contains no valid unit or sample identifiers.")
    }
    return(vals)
  }
  as.character(sample)
}

#' Match requested `sample` names against expanded inner units of a tarball
#' @noRd
.match_tar_members <- function(inner_units, wanted, counts = NULL) {
  if (length(inner_units) == 0L || length(wanted) == 0L) {
    return(list(units = list(), unmatched = wanted))
  }
  labels_up <- toupper(vapply(inner_units, function(u) u$label %||% "", character(1)))
  samples_up <- toupper(vapply(inner_units, function(u) u$sample %||% "", character(1)))
  mids_up <- toupper(vapply(inner_units, function(u) .member_sample_id(u) %||% "", character(1)))
  base_up <- toupper(basename(vapply(inner_units, function(u) u$label %||% "", character(1))))

  # callers may pass a GSM for a member
  gsm_to_mid <- NULL
  has_gsm_query <- any(grepl("^GSM[0-9]+$", toupper(trimws(wanted))))
  if (has_gsm_query && !is.null(counts) && any(nzchar(mids_up))) {
    rows <- .sample_rows_or_null(counts)
    if (is.data.frame(rows) && nrow(rows) > 0L) {
      raw_mids <- vapply(inner_units, function(u) .member_sample_id(u) %||% NA_character_, character(1))
      valid_m <- !is.na(raw_mids) & nzchar(raw_mids)
      if (any(valid_m) && !anyDuplicated(raw_mids[valid_m])) {
        gsms <- .match_gsm(raw_mids[valid_m], rows)
        if (!is.null(gsms)) {
          gsm_to_mid <- stats::setNames(which(valid_m), toupper(gsms))
        }
      }
    }
  }

  picked_idx <- integer(0)
  unmatched <- character(0)
  for (s in wanted) {
    w <- toupper(trimws(s))
    if (identical(w, "FIRST")) {
      picked_idx <- c(picked_idx, 1L)
      next
    }
    hit <- match(w, labels_up)
    if (is.na(hit)) {
      hits <- which(samples_up == w)
      if (length(hits) > 0L) hit <- hits[1]
    }
    if (is.na(hit)) {
      hits <- which(mids_up == w)
      if (length(hits) > 0L) hit <- hits[1]
    }
    if (is.na(hit) && !is.null(gsm_to_mid) && w %in% names(gsm_to_mid)) {
      hit <- unname(gsm_to_mid[[w]])
    }
    if (is.na(hit)) {
      # "HN1" must not match HN10_foo.rds
      pref_hits <- which(startsWith(base_up, paste0(w, "_")) | startsWith(base_up, paste0(w, ".")))
      if (length(pref_hits) == 1L) hit <- pref_hits[1]
    }
    if (is.na(hit)) {
      unmatched <- c(unmatched, s)
    } else {
      picked_idx <- c(picked_idx, hit)
    }
  }
  picked_idx <- unique(picked_idx)
  list(units = inner_units[picked_idx], unmatched = unmatched)
}

#' A unit, or every member when it is an archive
#'
#' With `skip_failed`, an unreadable archive stays one unit.
#' @noRd
.all_members <- function(counts, u, skip_failed = FALSE) {
  if (!identical(u$fmt, "tar")) {
    return(list(u))
  }
  inner <- tryCatch(
    .expand_tar_units(counts, u, extract = TRUE),
    error = function(e) if (isTRUE(skip_failed)) NULL else stop(e)
  )
  # the read step fails on the archive itself and records it
  if (is.null(inner)) {
    return(list(u))
  }
  if (length(inner) > 1L && .effective_progress(counts)) {
    cli::cli_alert_info(
      "{basename(u$files[[1]]$name)} holds {length(inner)} units; reading all {length(inner)}."
    )
  }
  inner
}

#' A unit, or its only member when it is an archive
#' @noRd
.sole_member <- function(counts, u) {
  if (!identical(u$fmt, "tar")) {
    return(u)
  }
  inner <- .expand_tar_units(counts, u, extract = FALSE)
  if (length(inner) > 1L) {
    cli::cli_abort(c(
      "{basename(u$files[[1]]$name)} holds {length(inner)} units.",
      "i" = "Pass {.arg sample} (e.g. {.val {inner[[1]]$member_id %||% inner[[1]]$label}} or {.code sample = \"first\"}), or use {.fn seqout_seurat}, {.fn seqout_sce}, or {.fn matrices}.",
      "i" = "Inspect all members with {.code SeqoutUnits(counts, expand_tar = TRUE)}."
    ))
  }
  .expand_tar_units(counts, u, extract = TRUE)[[1]]
}

#' The archives among the units, preferred ones first
#' @noRd
.tars_first <- function(units) {
  tars <- Filter(function(u) identical(u$fmt, "tar"), units)
  tars[order(!vapply(tars, function(u) isTRUE(u$preferred), logical(1)))]
}

#' @noRd
.select_units <- function(counts, sample = NULL, skip_failed = FALSE) {
  sample <- .resolve_sample_arg(counts, sample)
  all_units <- .counts_units(counts, preferred_only = FALSE)
  preferred_units <- Filter(function(u) isTRUE(u$preferred), all_units)

  if (is.null(sample)) {
    return(unlist(lapply(preferred_units, .all_members, counts = counts, skip_failed = skip_failed), recursive = FALSE) %||% list())
  }

  # the first preferred unit may itself be a tar
  if (length(sample) == 1L && identical(toupper(trimws(sample)), "FIRST")) {
    if (length(preferred_units) == 0L) {
      cli::cli_abort("No unit for {.val {sample}}; inspect the table from {.fn seqout_counts}.")
    }
    first_u <- preferred_units[[1]]
    if (identical(first_u$fmt, "tar")) {
      return(.expand_tar_units(counts, first_u, sample = "first", extract = TRUE))
    }
    return(list(first_u))
  }

  # top-level units first; the rest may sit inside tarballs
  labels_up <- toupper(vapply(all_units, function(u) u$label, character(1)))
  samples_up <- toupper(vapply(all_units, function(u) u$sample %||% "", character(1)))
  preferred_flag <- vapply(all_units, function(u) isTRUE(u$preferred), logical(1))

  resolved <- list()
  unmatched <- character(0)
  for (s in sample) {
    w <- toupper(trimws(s))
    hit <- match(w, labels_up)
    if (is.na(hit)) {
      shits <- which(samples_up == w & preferred_flag)
      if (length(shits) > 0L) hit <- shits[1]
    }
    if (!is.na(hit)) {
      resolved <- c(resolved, .all_members(counts, all_units[[hit]], skip_failed))
    } else {
      unmatched <- c(unmatched, s)
    }
  }

  if (length(unmatched) > 0L) {
    remaining <- unmatched
    for (tu in .tars_first(all_units)) {
      if (length(remaining) == 0L) break
      inner_all <- tryCatch(
        .expand_tar_units(counts, tu, extract = FALSE),
        error = function(e) {
          if (!isTRUE(skip_failed)) stop(e)
          cli::cli_warn("Skipping an unreadable archive: {conditionMessage(e)}")
          NULL
        }
      )
      if (is.null(inner_all)) next
      matched <- .match_tar_members(inner_all, remaining, counts = counts)
      if (length(matched$units) > 0L) {
        extracted <- .expand_tar_units(
          counts, tu,
          sample = vapply(matched$units, function(u) u$label, character(1)),
          extract = TRUE
        )
        resolved <- c(resolved, extracted)
        remaining <- matched$unmatched
      }
    }
    unmatched <- remaining
  }

  if (length(unmatched) > 0L) {
    cli::cli_abort("No unit for {.val {unmatched}}; inspect the table from {.fn seqout_counts} (or {.code SeqoutUnits(counts, expand_tar = TRUE)}).")
  }
  out_labels <- vapply(resolved, function(u) u$label, character(1))
  resolved[!duplicated(out_labels)]
}

#' @noRd
.check_counts <- function(x) {
  if (!inherits(x, "seqout_counts")) {
    cli::cli_abort("{.arg counts} must be a {.cls seqout_counts} (from {.fn seqout_counts}).")
  }
  invisible(x)
}

#' @noRd
.select_unit <- function(counts, sample, expand_tar = FALSE) {
  sample <- .resolve_sample_arg(counts, sample)
  accession <- .handle(counts)$accession
  all_units <- .counts_units(counts, preferred_only = FALSE)
  preferred <- vapply(all_units, function(u) isTRUE(u$preferred), logical(1))
  if (is.null(sample)) {
    preferred_units <- all_units[preferred]
    if (length(preferred_units) != 1) {
      cli::cli_abort(c(
        "{accession} has {length(preferred_units)} units.",
        "i" = "Pass {.arg sample} (or {.code sample = \"first\"}), or use {.fn matrices}. Inspect the table from {.fn seqout_counts}."
      ))
    }
    picked <- preferred_units[[1]]
    return(if (isTRUE(expand_tar)) .sole_member(counts, picked) else picked)
  }
  if (length(sample) != 1L) {
    cli::cli_abort("{.arg sample} must name a single unit for {.fn seqout_matrix}; use {.fn matrices} or {.fn seqout_seurat} for multiple units.")
  }
  want <- toupper(trimws(sample))
  labels <- toupper(vapply(all_units, function(u) u$label, character(1)))
  hit <- match(want, labels)
  if (!is.na(hit)) {
    picked <- all_units[[hit]]
    return(if (isTRUE(expand_tar)) .sole_member(counts, picked) else picked)
  }
  samples <- toupper(vapply(all_units, function(u) u$sample %||% "", character(1)))
  hit <- which(samples == want & preferred)
  if (length(hit) > 0) {
    return(all_units[[hit[1]]])
  }
  if (identical(want, "FIRST")) {
    preferred_units <- all_units[preferred]
    if (length(preferred_units) > 0) {
      picked <- preferred_units[[1]]
      if (isTRUE(expand_tar) && identical(picked$fmt, "tar")) {
        return(.expand_tar_units(counts, picked, sample = "first", extract = TRUE)[[1]])
      }
      return(picked)
    }
  }
  if (isTRUE(expand_tar)) {
    for (tu in .tars_first(all_units)) {
      inner_all <- .expand_tar_units(counts, tu, extract = FALSE)
      matched <- .match_tar_members(inner_all, sample, counts = counts)
      if (length(matched$units) > 0L) {
        return(.expand_tar_units(counts, tu, sample = matched$units[[1]]$label, extract = TRUE)[[1]])
      }
    }
  }
  cli::cli_abort("No unit for {.val {sample}}; inspect the table from {.fn seqout_counts}.")
}

#' @noRd
.unit_urls <- function(unit) {
  unique(c(
    vapply(unit$files, function(f) f$url, character(1)),
    vapply(unit$metadata_files, function(f) f$url, character(1))
  ))
}

#' List the units inside a tar or zip archive, and extract the selected ones
#'
#' `<tar>.extracted/.tar_members.txt` caches the member list.
#'
#' @param counts A `seqout_counts` object.
#' @param unit The `tar` unit to expand.
#' @param sample Optional character vector of member labels/IDs (or `"first"`)
#'   to keep and extract. `NULL` keeps every preferred member unit.
#' @param extract Extract the selected members. `FALSE` only lists them.
#'
#' @return A list of units that carry the outer metadata and spatial files.
#' @noRd
.expand_tar_units <- function(counts, unit, sample = NULL, extract = TRUE) {
  .fetch_unit(counts, unit)
  # files[[1]] is the archive, never a metadata file
  tar_path <- .unit_paths(counts, unit$files[[1]]$url)[1]
  int_err <- .check_file_integrity(tar_path)
  if (!is.na(int_err)) {
    cli::cli_abort(
      "{.file {basename(tar_path)}} failed integrity check ({int_err}) at {.path {tar_path}}."
    )
  }
  dest <- paste0(tar_path, ".extracted")
  manifest_file <- file.path(dest, ".tar_members.txt")
  is_zip <- .is_zip(tar_path)

  if (file.exists(manifest_file)) {
    entries <- readLines(manifest_file, warn = FALSE)
    entries <- entries[nzchar(entries)]
  } else if (dir.exists(dest)) {
    entries <- list.files(dest, recursive = TRUE)
    entries <- entries[basename(entries) != ".tar_members.txt"]
  } else {
    listed <- tryCatch(
      if (is_zip) utils::unzip(tar_path, list = TRUE)$Name else utils::untar(tar_path, list = TRUE),
      error = function(e) {
        cli::cli_abort(
          "Could not list archive {.file {basename(tar_path)}} at {.path {tar_path}}: {conditionMessage(e)}"
        )
      }
    )
    listed <- listed[!grepl("/$", listed)]
    wanted_raw <- listed[.wanted_member(listed) | .is_zip(listed)]
    if (length(wanted_raw) == 0L) {
      cli::cli_abort("{basename(tar_path)}: no readable matrix inside.")
    }
    if (any(.is_zip(wanted_raw))) {
      # a nested zip hides its members until unpacked
      tmp <- tempfile("untar", tmpdir = .handle(counts)$cache_dir)
      # clears a failed extraction; a no-op after the rename
      on.exit(unlink(tmp, recursive = TRUE), add = TRUE)
      extractor <- if (is_zip) utils::unzip else utils::untar
      extractor(tar_path, files = wanted_raw, exdir = tmp)
      zips <- list.files(tmp, "\\.zip$", recursive = TRUE, full.names = TRUE, ignore.case = TRUE)
      for (z in zips) {
        .unzip_members(z, tools::file_path_sans_ext(z))
        unlink(z)
      }
      found <- list.files(tmp, recursive = TRUE)
      if (length(found) == 0L) {
        unlink(tmp, recursive = TRUE)
        cli::cli_abort("{basename(tar_path)}: no readable matrix inside.")
      }
      writeLines(found, file.path(tmp, ".tar_members.txt"))
      if (!file.rename(tmp, dest)) {
        unlink(tmp, recursive = TRUE)
        cli::cli_abort("Could not move extracted archive to {.path {dest}}.")
      }
      entries <- found
    } else {
      dir.create(dest, recursive = TRUE, showWarnings = FALSE)
      writeLines(wanted_raw, manifest_file)
      entries <- wanted_raw
    }
  }
  # untar needs the exact entry name, "./" included
  clean_members <- sub("^\\./+", "", entries)
  raw_map <- stats::setNames(entries, clean_members)

  roles <- file_role(clean_members)
  if (length(clean_members) == 0L || all(roles == "skip")) {
    cli::cli_abort("{basename(tar_path)}: no readable matrix inside.")
  }
  keep <- which(roles != "skip" | .is_spatial_asset(clean_members))
  rows <- lapply(keep, function(i) {
    member <- clean_members[i]
    gsm <- c(.gsm_in(basename(member)), .gsm_in(member), NA_character_)[1]
    list(
      url = file.path(dest, member),
      role = roles[i],
      sample = gsm,
      platform = NA_character_,
      member = member,
      name = member
    )
  })

  handle <- .handle(counts)
  units <- .group_units(.records_to_tibble(rows), handle$accession, handle$assay)
  if (length(units) == 0L) {
    cli::cli_abort("{basename(tar_path)}: no readable matrix inside.")
  }
  preferred <- Filter(function(u) isTRUE(u$preferred), units)
  if (length(preferred) > 0L) {
    units <- preferred
  }

  archive_spatial <- Filter(function(f) f$role == "skip", rows)
  single_inner <- length(units) == 1L
  units <- lapply(units, function(inner) {
    inner$member_id <- .member_sample_id(inner)
    inner$tar_archive <- basename(tar_path)
    # members rarely repeat the GSM, and series-level annotation sits outside
    if (is.null(inner$sample) || is.na(inner$sample)) {
      if (!is.null(unit$sample) && !is.na(unit$sample)) inner$sample <- unit$sample
    }
    if (is.null(inner$platform) || is.na(inner$platform)) {
      inner$platform <- unit$platform %||% NA_character_
    }
    if (length(unit$metadata_files) > 0L) {
      seen <- vapply(inner$metadata_files, function(f) f$url, character(1))
      extra <- Filter(function(f) !(f$url %in% seen), unit$metadata_files)
      inner$metadata_files <- c(inner$metadata_files, extra)
    }
    own_spatial <- if (single_inner) {
      archive_spatial
    } else {
      u_dir <- unique(dirname(vapply(inner$files, function(f) f$name, character(1))))
      Filter(function(sf) {
        (!is.na(inner$sample) && identical(sf$sample, inner$sample)) ||
          (dirname(sf$name) %in% u_dir)
      }, archive_spatial)
    }
    inner$spatial_files <- .spatial_for(inner, c(unit$spatial_files, own_spatial))
    inner
  })

  if (!is.null(sample)) {
    matched <- .match_tar_members(units, as.character(sample), counts = counts)
    if (length(matched$units) == 0L) {
      cli::cli_abort(
        "{basename(tar_path)}: no member matched {.val {sample}}; inspect members with {.code SeqoutUnits(counts, expand_tar = TRUE)}."
      )
    }
    units <- matched$units
  }

  if (isTRUE(extract)) {
    need_rel <- unique(unlist(lapply(units, function(u) {
      all_f <- c(u$files, u$metadata_files, u$spatial_files)
      rels <- vapply(all_f, function(f) {
        if (!is.null(f$member) && !is.na(f$member) && nzchar(f$member)) f$member else NA_character_
      }, character(1))
      rels[!is.na(rels)]
    }), use.names = FALSE))
    missing_rel <- need_rel[!file.exists(file.path(dest, need_rel))]
    if (length(missing_rel) > 0L) {
      raw_to_extract <- unname(raw_map[missing_rel])
      raw_to_extract <- raw_to_extract[!is.na(raw_to_extract)]
      if (length(raw_to_extract) > 0L) {
        tmp <- tempfile("untar", tmpdir = handle$cache_dir)
        on.exit(unlink(tmp, recursive = TRUE), add = TRUE)
        extractor <- if (is_zip) utils::unzip else utils::untar
        extractor(tar_path, files = raw_to_extract, exdir = tmp)
        for (rel in missing_rel) {
          src <- file.path(tmp, rel)
          dst <- file.path(dest, rel)
          if (file.exists(src) && !file.exists(dst)) {
            dir.create(dirname(dst), recursive = TRUE, showWarnings = FALSE)
            if (!file.rename(src, dst)) {
              file.copy(src, dst, overwrite = FALSE)
            }
          }
        }
      }
    }
  }
  units
}

#' First preferred unit inside a tar archive
#' @noRd
.expand_tar <- function(counts, unit) {
  units <- .expand_tar_units(counts, unit, extract = TRUE)
  units[[1]]
}

#' @noRd
.is_zip <- function(x) grepl("\\.zip$", x, ignore.case = TRUE)

#' The GSM in a name, or nothing
#' @noRd
.gsm_in <- function(x) regmatches(x, regexpr("GSM[0-9]+", x))

#' Whether an archive member is a matrix file or a spatial asset
#' @noRd
.wanted_member <- function(x) {
  file_role(x) != "skip" | .is_spatial_asset(x)
}

#' Extract the matrix files and spatial assets of a zip into a directory
#' @noRd
.unzip_members <- function(path, out) {
  names <- tryCatch(utils::unzip(path, list = TRUE)$Name, error = function(e) character())
  names <- names[!grepl("/$", names)]
  names <- names[.wanted_member(names)]
  if (length(names) > 0) {
    utils::unzip(path, files = names, exdir = out)
  }
}

#' Whether a unit URL is a local path
#'
#' Extracted tar members use local paths, so the fetch must skip them.
#' @noRd
.is_local_path <- function(x) {
  !grepl("^[A-Za-z][A-Za-z0-9+.-]*://", x)
}

#' @noRd
.unit_paths <- function(counts, urls) {
  if (length(urls) == 0L) {
    return(character(0))
  }
  ifelse(.is_local_path(urls), urls, file.path(.handle(counts)$cache_dir, basename(urls)))
}

#' Take the files of a GEA experiment out of its archives
#'
#' GEA lists each file under its own URL, but serves only
#' `<accession>.processed.zip` and `<accession>.raw.zip`. The per-file URLs
#' answer 404. The wanted members are unzipped into the cache, where the
#' download that follows finds them.
#' @noRd
.fetch_gea_members <- function(counts, urls) {
  h <- .handle(counts)
  if (!startsWith(h$accession, "E-GEAD-") || length(urls) == 0L) {
    return(invisible())
  }
  want <- urls[!file.exists(.dest_paths(urls, h$cache_dir)) & !grepl("\\.zip$", urls)]
  for (kind in c("processed", "raw")) {
    if (length(want) == 0L) {
      break
    }
    zip_url <- paste0(dirname(want[1]), "/", h$accession, ".", kind, ".zip")
    # an experiment can have only one of the two archives
    zip <- tryCatch(
      .download_files(zip_url, h$cache_dir, quiet = !.effective_progress(counts)),
      error = function(e) NULL
    )
    if (is.null(zip)) {
      next
    }
    members <- tryCatch(utils::unzip(zip, list = TRUE)$Name, error = function(e) {
      # a truncated archive fails every later call
      unlink(zip)
      cli::cli_abort("{.file {basename(zip)}} is not a complete zip archive; it was removed, try again.")
    })
    # files = character(0) extracts the whole archive
    members <- members[basename(members) %in% basename(want)]
    if (length(members) == 0L) {
      next
    }
    # unzip to scratch and rename. An interrupted copy must not pass for the file
    tmp <- tempfile("unzip", tmpdir = h$cache_dir)
    on.exit(unlink(tmp, recursive = TRUE), add = TRUE)
    utils::unzip(zip, files = members, exdir = tmp, junkpaths = TRUE)
    got <- list.files(tmp)
    file.rename(file.path(tmp, got), file.path(h$cache_dir, got))
    unlink(tmp, recursive = TRUE)
    want <- want[!basename(want) %in% got]
  }
  if (length(want) > 0L) {
    cli::cli_abort(
      "{.val {basename(want)}} {?is/are} in neither the processed nor the raw archive of {h$accession}."
    )
  }
  invisible()
}

#' The one download of the counts pipeline, so no caller forgets the GEA step
#' @noRd
.counts_download <- function(counts, urls, names = NULL) {
  remote <- !.is_local_path(urls)
  urls <- urls[remote]
  if (!is.null(names)) names <- names[remote]
  if (length(urls) == 0L) {
    return(character(0))
  }
  .fetch_gea_members(counts, urls)
  dest_dir <- .handle(counts)$cache_dir
  dest_paths <- if (is.null(names)) .dest_paths(urls, dest_dir) else file.path(dest_dir, names)
  # an interrupted run can leave a truncated file in the cache
  existing <- which(file.exists(dest_paths))
  corrupt <- integer(0)
  for (i in existing) {
    err <- .check_file_integrity(dest_paths[i])
    if (!is.na(err)) {
      cli::cli_warn(
        "Cached file {.file {basename(dest_paths[i])}} failed integrity check ({err}); re-downloading."
      )
      corrupt <- c(corrupt, i)
    }
  }
  if (length(corrupt) > 0L) {
    .download_files(
      urls[corrupt], dest_dir,
      names = if (!is.null(names)) names[corrupt],
      overwrite = TRUE, quiet = !.effective_progress(counts)
    )
    # the extraction came from the corrupt archive
    for (p in dest_paths[corrupt]) {
      unlink(paste0(p, ".extracted"), recursive = TRUE)
    }
  }
  .download_files(
    urls, dest_dir,
    names = names, quiet = !.effective_progress(counts)
  )
}

#' @noRd
.fetch_unit <- function(counts, unit, extra_urls = character(0)) {
  urls <- unique(c(.unit_urls(unit), extra_urls))
  .counts_download(counts, urls[!.is_local_path(urls)])
}

#' Unwrap a tar file of a single file
#'
#' @noRd
.unwrap_single_tar <- function(path) {
  if (!.ends_any(.strip_compression(tolower(path)), c(".tar", ".tgz"))) {
    return(path)
  }
  dest <- paste0(path, ".unwrapped")
  if (!dir.exists(dest)) {
    # extract to scratch and rename. Partial dest must fail cache trust
    tmp <- tempfile("untar", tmpdir = dirname(path))
    ok <- tryCatch(utils::untar(path, exdir = tmp), error = function(e) 1L)
    if (!identical(as.integer(ok), 0L)) {
      unlink(tmp, recursive = TRUE)
      return(path)
    }
    file.rename(tmp, dest)
  }
  members <- list.files(dest, recursive = TRUE, full.names = TRUE)
  members <- members[file_role(members) != "skip"]
  if (length(members) == 1L) members else path
}

#' @noRd
.read_unit <- function(counts, unit, stream_cap = NULL, annotated_only = FALSE) {
  if (identical(unit$fmt, "tar")) {
    inner <- .expand_tar_units(counts, unit, extract = TRUE)
    if (length(inner) > 1L) {
      cli::cli_abort(c(
        "{basename(unit$files[[1]]$name)} holds {length(inner)} units.",
        "i" = "Select a specific member with {.arg sample}, or combine all members with {.fn seqout_seurat}, {.fn seqout_sce}, or {.fn matrices}."
      ))
    }
    return(.read_unit(counts, inner[[1]], stream_cap = stream_cap, annotated_only = annotated_only))
  }
  h <- .handle(counts)
  spatial_paths <- .unit_paths(counts, .unit_spatial_urls(unit))
  .fetch_unit(counts, unit, extra_urls = .unit_spatial_urls(unit))
  file_roles <- vapply(unit$files, function(f) f$role, character(1))
  file_urls <- vapply(unit$files, function(f) f$url, character(1))
  file_names <- vapply(unit$files, function(f) f$name, character(1))
  first_role <- !duplicated(file_roles)
  by_role <- as.list(.unit_paths(counts, file_urls[first_role]))
  names(by_role) <- file_roles[first_role]
  for (p in unlist(by_role, use.names = FALSE)) {
    err <- .check_file_integrity(p)
    if (!is.na(err)) {
      cli::cli_abort("Corrupted or truncated file {.file {basename(p)}} ({err}) at {.path {p}}.")
    }
  }
  by_role <- lapply(by_role, .unwrap_single_tar)
  if (identical(unit$fmt, "10x_mtx") && length(file_roles) > length(by_role)) {
    picked <- .pick_by_length(
      by_role[["mtx"]],
      .unit_paths(counts, file_urls[file_roles == "barcodes"]),
      .unit_paths(counts, file_urls[file_roles == "features"])
    )
    by_role[c("barcodes", "features")] <- picked
  }

  # grouped on its name beside cell and gene files, yet a dense table
  dense <- identical(unit$fmt, "10x_mtx") && !.is_matrix_market(by_role[["mtx"]])
  parsed <- switch(if (dense) "table" else unit$fmt,
    "10x_mtx" = .read_10x_mtx(
      by_role[["mtx"]], by_role[["barcodes"]], by_role[["features"]],
      feature_type = h$feature_type
    ),
    "10x_h5" = .read_10x_h5(
      by_role[["h5"]],
      feature_type = h$feature_type, label = unit$label
    ),
    "h5ad" = .read_h5ad(by_role[["h5ad"]], label = unit$label),
    "h5mu" = .read_h5mu(by_role[["h5mu"]], assay = h$assay, label = unit$label),
    "loom" = .read_loom(by_role[["loom"]], label = unit$label),
    "rds" = .read_rds(by_role[["rds"]], assay = h$assay),
    "table" = .read_table(by_role[["table"]] %||% by_role[["mtx"]]),
    "rcc" = .read_rcc(by_role[["rcc"]], label = unit$label),
    "dcc" = .read_dcc(by_role[["dcc"]], label = unit$label),
    cli::cli_abort("{unit$label}: no reader for format {.val {unit$fmt}}.")
  )

  n_samples <- if (exists("n_samples", envir = h$cache, inherits = FALSE)) {
    base::get("n_samples", envir = h$cache)
  } else {
    0L
  }
  decided <- if (unit$fmt %in% names(.fmt_kind)) {
    list(kind = .fmt_kind[[unit$fmt]], evidence = paste(unit$fmt, "file"))
  } else {
    .infer_kind(rownames(parsed$obs), n_samples)
  }

  .finish_unit(
    counts, unit, parsed, decided,
    source = paste(file_names, collapse = ", "),
    spatial_files = spatial_paths[file.exists(spatial_paths)],
    stream_cap = stream_cap,
    annotated_only = annotated_only
  )
}

#' Everything a parsed matrix gains from its unit: names, annotation, kind
#'
#' The one-matrix read and each modality of an .h5mu both end here, so the two
#' cannot drift. A modality passes no spatial files and no cap.
#' @noRd
.finish_unit <- function(counts, unit, parsed, decided, source,
                         spatial_files = character(0), stream_cap = NULL,
                         annotated_only = FALSE) {
  h <- .handle(counts)
  # a reader that found the file features by observations says so
  X <- if (isTRUE(parsed$genes_by_cells)) parsed$X else .transpose(parsed$X)
  dimnames(X) <- list(rownames(parsed$var), rownames(parsed$obs))
  obs <- parsed$obs
  sidecar_joins <- NULL
  cell_annotated <- NULL
  if (length(unit$metadata_files) > 0) {
    obs <- .attach_unit_metadata(obs, counts, unit)
    sidecar_joins <- attr(obs, ".seqout_sidecar_joins", exact = TRUE)
    cell_annotated <- attr(obs, ".seqout_cell_annotated", exact = TRUE)
    attr(obs, ".seqout_sidecar_joins") <- NULL
    attr(obs, ".seqout_cell_annotated") <- NULL
  }
  obs <- .attach_spatial_metadata(obs, unit, spatial_files)
  spatial_dir <- .stage_spatial_dir(counts, unit, spatial_files)
  # each cell's library in a pooled matrix, read below like any column
  tags <- if (!"library" %in% names(obs)) .library_tags(rownames(obs))
  if (!is.null(tags)) obs[["library"]] <- tags
  # one-column bulk unit: name it the GSM, keep the submitter name as label
  if (ncol(X) == 1L && grepl("^GSM[0-9]+$", unit$sample %||% "")) {
    if (!"label" %in% names(obs)) obs[["label"]] <- colnames(X)
    colnames(X) <- rownames(obs) <- unit$sample
  }
  # before stream_cap, or the cap samples empty droplets
  if (!is.null(cell_annotated) && length(cell_annotated) == ncol(X)) {
    n_total <- ncol(X)
    n_ann <- sum(cell_annotated)
    if (isTRUE(annotated_only)) {
      if (n_ann > 0L) {
        X <- X[, cell_annotated, drop = FALSE]
        obs <- obs[cell_annotated, , drop = FALSE]
        if (.effective_progress(counts)) {
          cli::cli_inform(
            "{unit$label}: kept {n_ann} of {n_total} annotated cell{?s} ({.code annotated_only = TRUE})."
          )
        }
      }
    } else if (n_ann > 0L && n_ann < n_total) {
      unmatched_idx <- which(!cell_annotated)
      frac_ann <- n_ann / n_total
      if (frac_ann < 0.5) {
        probe_idx <- if (length(unmatched_idx) > 5000L) {
          unmatched_idx[unique(as.integer(round(seq(1, length(unmatched_idx), length.out = 5000L))))]
        } else {
          unmatched_idx
        }
        u_tot <- if (methods::is(X, "Matrix")) {
          Matrix::colSums(X[, probe_idx, drop = FALSE], na.rm = TRUE)
        } else {
          colSums(X[, probe_idx, drop = FALSE], na.rm = TRUE)
        }
        med_u <- stats::median(u_tot, na.rm = TRUE)
        if ((is.finite(med_u) && med_u < 50) || (n_total >= 5000L && frac_ann < 0.1)) {
          cli::cli_inform(c(
            "{unit$label} appears unfiltered ({n_total} droplets; unmatched median UMI {round(med_u, 1)}): cell-level sidecar matched {n_ann}/{n_total} ({sprintf('%.1f%%', 100 * frac_ann)}) cells, leaving {n_total - n_ann} droplets with NA cell annotations.",
            i = "Pass {.code annotated_only = TRUE} to keep only annotated cells."
          ))
        }
      }
    }
  } else if (isTRUE(annotated_only) && length(unit$metadata_files) > 0L) {
    cli::cli_inform(
      "{unit$label}: no cell-level sidecar annotation matched; keeping all {ncol(X)} cells."
    )
  }
  if (!is.null(stream_cap) && ncol(X) > stream_cap) {
    keep_idx <- sort(sample.int(ncol(X), stream_cap))
    X <- X[, keep_idx, drop = FALSE]
    obs <- obs[keep_idx, , drop = FALSE]
  }
  slice_key <- unit$sample %||% unit$label

  structure(
    list(
      X = X, obs = obs, var = parsed$var,
      kind = decided$kind, evidence = decided$evidence,
      fmt = unit$fmt, accession = unit$sample %||% h$accession,
      sample = unit$sample %||% NA_character_,
      member_id = .member_sample_id(unit),
      unit = unit$label,
      source = source,
      sidecar_joins = sidecar_joins,
      spatial_dirs = if (!is.null(spatial_dir)) stats::setNames(list(spatial_dir), slice_key),
      spatial_images = parsed$spatial_images
    ),
    class = "seqout_matrix"
  )
}

#' @export
print.seqout_matrix <- function(x, ...) {
  label <- if (identical(x$kind, "single_cell")) "cells" else "obs"
  cli::cli_inform(c(
    "{.cls seqout_matrix}",
    " " = "{x$accession}: {nrow(x$X)} genes x {ncol(x$X)} {label}",
    " " = "Kind:   {x$kind}",
    " " = "Format: {x$fmt}",
    " " = "Source: {x$source}"
  ))
  invisible(x)
}

#' The modality a unit carries, from its file names
#' @noRd
.unit_modality <- function(u) {
  found <- stats::na.omit(.modality_in_vec(.own_names(u)))
  if (length(found) == 0) NA_character_ else found[[1]]
}

#' Group selected units by modality, keyed by sample
#'
#' Only samples with more than one modality can make a multimodal object.
#' `sample` holds labels or accessions. The caller resolved `"first"`.
#' @noRd
.modal_groups <- function(counts, sample = NULL) {
  units <- .counts_units(counts, preferred_only = FALSE)
  if (!is.null(sample)) {
    want <- toupper(trimws(as.character(sample)))
    keep <- vapply(units, function(u) {
      toupper(u$label) %in% want || toupper(u$sample %||% "") %in% want
    }, logical(1))
    units <- units[keep]
  }
  mods <- vapply(units, .unit_modality, character(1))
  units <- units[!is.na(mods)]
  mods <- mods[!is.na(mods)]
  if (length(units) == 0) {
    return(NULL)
  }
  keys <- vapply(units, function(u) u$sample %||% NA_character_, character(1))
  if (anyNA(keys)) {
    return(NULL)
  }
  per_sample <- split(mods, keys)
  if (!any(vapply(per_sample, function(m) length(unique(m)) > 1L, logical(1)))) {
    return(NULL)
  }
  # a sample without a modality that the others have misaligns the assays
  shared <- Reduce(intersect, lapply(per_sample, unique))
  if (length(shared) < 2L) {
    return(NULL)
  }
  out <- lapply(shared, function(m) .one_unit_per_sample(units[mods == m], m))
  stats::setNames(out, shared)
}

#' Keep the best-ranked unit for each sample within a modality
#'
#' Units of the same modality share a sample key. Extra formats or raw
#' copies overwrite the preferred unit.
#' @noRd
.one_unit_per_sample <- function(units, assay) {
  keys <- vapply(units, function(u) u$sample %||% NA_character_, character(1))
  if (!anyDuplicated(keys)) {
    return(units)
  }
  ranks <- .unit_ranks(units, assay)
  best <- vapply(
    split(seq_along(units), keys),
    function(i) i[which.min(ranks[i])], integer(1)
  )
  units[sort(best)]
}

#' Read each modality into one matrix, on the cells they share
#'
#' Binding uses the sample accession as the cell-name prefix, so the same cell
#' carries the same name in every modality.
#' @noRd
.read_modalities <- function(counts, groups, max_cells = NULL, genes = NULL,
                             sample_metadata = FALSE, skip_failed = FALSE,
                             annotated_only = FALSE) {
  max_cells <- .check_max_cells(max_cells)
  .prefetch_units(counts, unlist(groups, recursive = FALSE), skip_failed = skip_failed)
  failed_all <- list()
  per_mod <- Filter(function(x) length(x) > 0L, stats::setNames(
    Map(function(units, mod_name) {
      keep_g <- if (identical(mod_name, "rna")) genes else NULL
      res <- .read_units(
        counts, units,
        key = function(u) u$sample %||% u$label, genes = keep_g,
        skip_failed = skip_failed, annotated_only = annotated_only
      )
      fu <- attr(res, "failed_units", exact = TRUE)
      if (length(fu) > 0L) failed_all <<- c(failed_all, fu)
      res
    }, groups, names(groups)),
    names(groups)
  ))
  if (length(per_mod) < 2L) {
    return(NULL)
  }
  shared_samples <- Reduce(intersect, lapply(per_mod, names))
  if (length(shared_samples) == 0L) {
    return(NULL)
  }
  rows <- if (isTRUE(sample_metadata)) .sample_rows_or_null(counts) else NULL
  for (s in shared_samples) {
    aligned <- .on_shared_cells(lapply(per_mod, `[[`, s), max_cells)
    if (is.null(aligned)) next
    for (m_name in names(per_mod)) {
      mm <- aligned[[m_name]]
      if (identical(m_name, names(per_mod)[1]) && is.data.frame(rows) && nrow(rows) > 0L) {
        mm <- .attach_sample_metadata(.fill_sample(mm), counts, rows)
      }
      per_mod[[m_name]][[s]] <- mm
    }
  }
  out <- Map(function(ms, m_name) {
    ms <- ms[shared_samples]
    is_lead <- identical(m_name, names(per_mod)[1])
    .bind_units(
      ms,
      labels = names(ms),
      audit = is_lead && (length(ms) >= 2L || length(failed_all) > 0L),
      failed_units = if (is_lead) failed_all else NULL
    )
  }, per_mod, names(per_mod))
  shared <- .on_shared_cells(out, max_cells = NULL)
  if (is.null(shared)) {
    cli::cli_warn(
      "The {length(out)} modalities share no cell names, so they stay separate."
    )
  }
  shared
}

#' Cut every modality to the cells they all have, at most `max_cells` of them
#'
#' @return `NULL` when no cell is in every modality.
#' @noRd
.on_shared_cells <- function(mods, max_cells = NULL) {
  max_cells <- .check_max_cells(max_cells)
  cells <- Reduce(intersect, lapply(mods, function(m) colnames(m$X)))
  if (length(cells) == 0L) {
    return(NULL)
  }
  if (!is.null(max_cells) && length(cells) > max_cells) {
    cells <- cells[sort(sample.int(length(cells), max_cells))]
  }
  lapply(mods, function(m) {
    # skip aligned ones; a subset copies the whole matrix
    if (identical(colnames(m$X), cells)) {
      return(m)
    }
    m$X <- m$X[, cells, drop = FALSE]
    m$obs <- m$obs[cells, , drop = FALSE]
    m
  })
}


#' @noRd
.sce_multimodal <- function(mods, assay_name = "counts", ...) {
  lead <- mods[[1]]
  args <- list(...)
  args$assays <- stats::setNames(list(lead$X), assay_name)
  if (is.null(args$colData) && ncol(lead$obs) > 0) {
    args$colData <- lead$obs
  }
  if (is.null(args$rowData) && ncol(lead$var) > 0) {
    args$rowData <- lead$var
  }
  sce <- do.call(SingleCellExperiment::SingleCellExperiment, args)
  for (m in names(mods)[-1]) {
    alt <- SingleCellExperiment::SingleCellExperiment(
      assays = stats::setNames(list(mods[[m]]$X), assay_name)
    )
    SingleCellExperiment::altExp(sce, .assay_name(m)) <- alt
  }
  sce
}

#' Count features that are NA in every cell, with no dense copy
#'
#' A sparse matrix stores NA explicitly, so a row is wholly NA only when it
#' holds one NA per column.
#' @noRd
.all_na_rows <- function(X) {
  if (!methods::is(X, "sparseMatrix")) {
    # anyNA scans and allocates nothing. The common case leaves here
    if (!anyNA(X)) {
      return(0L)
    }
    return(sum(rowSums(is.na(X)) == ncol(X)))
  }
  if (!anyNA(X@x)) {
    return(0L)
  }
  rows <- X@i[is.na(X@x)] + 1L
  sum(tabulate(rows, nrow(X)) == ncol(X))
}

#' Join the study's sample record onto the cells
#'
#' Sample accessions link cells to sample metadata. Existing `obs` columns
#' win because the submitter's per-cell values are more specific.
#' @noRd
.attach_sample_metadata <- function(m, counts, rows = .sample_rows_or_null(counts)) {
  if (is.null(counts) || !"sample" %in% names(m$obs)) {
    return(m)
  }
  if (is.null(rows) || nrow(rows) == 0) {
    return(m)
  }
  rows <- as.data.frame(rows)
  has_sample_sidecar <- is.list(m$sidecar_joins) && any(vapply(
    m$sidecar_joins,
    function(j) identical(j$level, "sample"),
    logical(1)
  ))
  gsm_key <- m$obs$sample
  if (!any(gsm_key %in% rows$accession)) {
    # "HN1" -> "patient HN1" -> GSM
    mid <- m$member_id %||% NA_character_
    mid_gsm <- if (length(mid) == 1L && !is.na(mid) && nzchar(mid)) {
      .match_gsm(mid, rows)
    } else {
      NULL
    }
    if (!is.null(mid_gsm)) {
      gsm_key <- rep(mid_gsm, nrow(m$obs))
      if (!"gsm" %in% names(m$obs)) m$obs[["gsm"]] <- gsm_key
    } else {
      mapped <- .cells_to_gsm(m, rows)
      if (!is.null(mapped)) {
        m <- mapped
        gsm_key <- m$obs$sample
      } else if (!has_sample_sidecar) {
        mapped_col <- .columns_to_gsm(m, rows)
        if (is.null(mapped_col)) {
          return(m)
        }
        m <- mapped_col
        gsm_key <- m$obs$sample
      } else {
        return(m)
      }
    }
  }
  existing_norm <- if (has_sample_sidecar) {
    gsub("[^a-z0-9]", "", tolower(names(m$obs)))
  } else {
    character(0)
  }
  add <- setdiff(names(rows), c(names(m$obs), "accession"))
  if (has_sample_sidecar) {
    add <- add[!(gsub("[^a-z0-9]", "", tolower(add)) %in% existing_norm)]
  }
  i <- match(gsm_key, rows$accession)
  for (nm in add) {
    value <- rows[[nm]][i]
    # a list column does not survive into meta.data
    if (!is.list(value)) m$obs[[nm]] <- value
  }
  m
}

#' @noRd
.sample_rows_or_null <- function(counts) {
  tryCatch(.sample_rows(counts), error = function(e) NULL)
}

#' Give every cell a sample: the unit's own, else the cell name
#' @noRd
.fill_sample <- function(m) {
  if (!"sample" %in% names(m$obs)) {
    sid <- if (!is.na(m$sample %||% NA_character_)) {
      m$sample
    } else if (!is.na(m$member_id %||% NA_character_)) {
      m$member_id
    } else {
      NA_character_
    }
    m$obs$sample <- if (!is.na(sid)) rep(sid, nrow(m$obs)) else rownames(m$obs)
  }
  m
}

#' Name each cell's GSM from a deposited per-cell sample column
#'
#' A series-level matrix pools every sample. The submitter's annotation says
#' which cell came from which, in the words of a sample's title.
#' @noRd
.cells_to_gsm <- function(m, rows) {
  columns <- list()
  for (nm in setdiff(names(m$obs), "sample")) {
    v <- m$obs[[nm]]
    if (!(is.character(v) || is.factor(v))) next
    v <- as.character(v)
    values <- unique(v[!is.na(v)])
    # one value per cell is a cell name, which .columns_to_gsm handles (unless 1 cell)
    if (length(values) > 0L &&
      (length(values) < length(v) || (length(v) == 1L && !identical(values, colnames(m$X))))) {
      columns[[nm]] <- list(v = v, values = values)
    }
  }
  # titles first: sorted populations make "T cell" a characteristic too
  for (field in .gsm_fields(rows)) {
    for (col in columns) {
      gsm <- .match_gsm(col$values, rows, fields = field)
      if (!is.null(gsm)) {
        m$obs[["sample"]] <- gsm[match(col$v, col$values)]
        return(m)
      }
    }
  }
  NULL
}

#' Name series-level columns after their GSMs
#'
#' Submitter ids sit in a sample's title, description or a characteristic.
#' Only a one-to-one match maps, otherwise the join is skipped with a warning.
#' @noRd
.columns_to_gsm <- function(m, rows) {
  gsm <- .match_gsm(colnames(m$X), rows)
  if (is.null(gsm)) {
    cli::cli_warn(c(
      "Sample metadata not joined: no sample field names the {ncol(m$X)} column{?s} one-to-one.",
      i = "Columns: {.val {utils::head(colnames(m$X), 3)}}{if (ncol(m$X) > 3) ', ...'}"
    ))
    return(NULL)
  }
  if (!"label" %in% names(m$obs)) {
    m$obs[["label"]] <- colnames(m$X)
  }
  m$obs[["sample"]] <- gsm
  colnames(m$X) <- gsm
  rownames(m$obs) <- gsm
  m
}

#' @noRd
.match_gsm <- function(cols, rows, fields = .gsm_fields(rows)) {
  if (length(cols) > nrow(rows)) {
    return(NULL)
  }
  # GEO strips leading zeros: header 0869, record 869
  key <- function(v) {
    v <- tolower(trimws(as.character(v)))
    digits <- !is.na(v) & grepl("^[0-9]+$", v)
    v[digits] <- sub("^0+(?=.)", "", v[digits], perl = TRUE)
    v
  }
  want <- key(cols)
  for (f in fields) {
    forms <- list(rows[[f]])
    # a title can end in the submitter's own id in brackets (GSE178341)
    if (f == "title") {
      tail <- regmatches(rows[[f]], regexec("\\[([^]]+)\\]\\s*$", rows[[f]]))
      forms <- c(forms, list(vapply(tail, function(m) m[2], character(1))))
    }
    # GEO writes "patient HN1", "donor P1"
    stripped <- sub(
      "^(patient|subject|donor|sample|specimen|individual|case)[[:space:]_:-]+",
      "",
      as.character(rows[[f]]),
      ignore.case = TRUE
    )
    if (!identical(stripped, as.character(rows[[f]]))) {
      forms <- c(forms, list(stripped))
    }
    for (have in lapply(forms, key)) {
      i <- match(want, have)
      if (!anyNA(i) && !anyDuplicated(i) && all(table(have)[want] == 1L)) {
        return(rows$accession[i])
      }
    }
  }
  NULL
}

#' Sample text a submitter id can sit in, in the order to try it
#' @noRd
.gsm_fields <- function(rows) {
  text <- names(rows)[vapply(rows, is.character, logical(1))]
  union(intersect(c("title", "description"), text), setdiff(text, "accession"))
}

#' The study's sample table, from the counts handle's cache
#'
#' `.counts_files()` fetches this table for a GSE. Reuse avoids another request.
#' @noRd
.sample_rows <- function(counts) {
  h <- .handle(counts)
  rows <- if (!is.null(h$cache) && exists("samples", envir = h$cache, inherits = FALSE)) {
    base::get("samples", envir = h$cache)
  } else {
    seqout_get(h$accession, con = h$con)$samples
  }
  # both paths spread the characteristics, so callers see one shape either way
  .unnest_characteristics(rows)
}

#' The counts handle behind whatever the caller passed
#' @noRd
.counts_of <- function(x, assay = "rna", con = .con()) {
  if (inherits(x, "seqout_counts")) {
    return(x)
  }
  if (rlang::is_string(x) && .in_archive(x, .geo_archives)) {
    return(tryCatch(seqout_counts(toupper(trimws(x)), assay = assay, con = con),
      error = function(e) NULL
    ))
  }
  NULL
}


#' Split a multiome unit into one matrix per feature class
#'
#' A 10x multiome stores genes and peaks in one matrix, identified by feature type.
#' @noRd
.split_feature_types <- function(m) {
  types <- m$var[["feature_type"]]
  if (is.null(types)) {
    return(NULL)
  }
  mods <- .feature_type_modality(types)
  known <- !is.na(mods)
  if (length(unique(mods[known])) < 2L) {
    return(NULL)
  }
  if (any(!known)) {
    dropped <- unique(as.character(types)[!known])
    cli::cli_warn(c(
      "{sum(!known)} feature{?s} of an unknown class {?is/are} left out of the assays.",
      i = "Unmapped: {.val {dropped}}."
    ))
  }
  parts <- lapply(split(which(known), mods[known]), function(i) {
    m$X <- m$X[i, , drop = FALSE]
    m$var <- m$var[i, , drop = FALSE]
    m
  })
  parts[.modal_order(names(parts))]
}

#' Fragments files for an ATAC study
#'
#' A fragments file holds one bgzipped BED-like row per ATAC fragment, with
#' columns `chrom`, `start`, `end`, `barcode` and `read_support`.
#'
#' Files download only when `download = TRUE`.
#'
#' GEO rarely holds the `.tbi` index Signac wants. A deposited one is
#' downloaded beside its file. Otherwise `index = TRUE` builds one after the
#' download, with the Rsamtools package. A file that is not bgzipped or not
#' sorted by coordinate (GSE184462 ships plain gzip sorted by barcode) is first
#' sorted and recompressed to `<name>.sorted.gz`, and `path` names that copy.
#'
#' @param counts A `seqout_counts` tibble from [seqout_counts()].
#' @param sample Sample accessions to keep. `NULL` returns every fragments file
#'   in the study.
#' @param download Fetch the files and report where they landed. `FALSE`, the
#'   default, only lists them.
#' @param index Build a `.tbi` index for each downloaded file that has none.
#'   Needs the Rsamtools package.
#' @param progress Show download progress. `NULL` inherits from `counts`.
#'
#' @return A tibble of `sample`, `file`, `url`, `indexed` and `path`. `path` is
#'   `NA` until the file is downloaded. A download adds `cells`: for each file,
#'   a data frame of the study's deposited per-cell annotation, one row per
#'   barcode the table names, with the barcode as it is in the file as row
#'   name. `NULL` when the study deposits no such table.
#'
#' @seealso [seqout_counts()] for the matrices, [seqout_counts_files()] for a
#'   unit's own files.
#'
#' @export
#' @examplesIf SeqoutOnline()
#' \donttest{
#' counts <- SeqoutListCounts("GSE156478", cache_dir = tempdir())
#' SeqoutFragments(counts)
#' }
#'
#' \dontrun{
#' # downloads a fragments file from NCBI GEO
#' frags <- SeqoutFragments(counts, sample = "GSM5065524", download = TRUE)
#' Signac::CreateFragmentObject(frags$path[1])
#' }
seqout_fragments <- function(counts, sample = NULL, download = FALSE,
                             index = TRUE, progress = NULL) {
  .check_counts(counts)
  counts <- .with_progress(counts, progress)
  out <- .find_fragments(counts, sample = sample, fallback_series = FALSE)
  if (nrow(out) == 0) {
    accession <- .handle(counts)$accession
    cli::cli_warn(c(
      "{accession} lists no fragments file.",
      i = "Only ATAC and multiome studies ship one."
    ))
    return(out)
  }
  if (isTRUE(download)) {
    out <- .download_fragments_tibble(counts, out)
    if (isTRUE(index)) out <- .index_fragments_tibble(out)
    out$cells <- .fragments_cells(counts, out)
  }
  if (!isTRUE(download) && !all(out$indexed) && .effective_progress(counts)) {
    cli::cli_inform(
      "No {.file .tbi} index is deposited; {.code download = TRUE} builds one (needs {.pkg Rsamtools})."
    )
  }
  out
}

#' Each fragments file's cells, annotated from the study's deposited tables
#'
#' Keeps only the barcodes a table names; the rest are background.
#' @noRd
.fragments_cells <- function(counts, out) {
  units <- .counts_units(counts, preferred_only = FALSE)
  lapply(seq_len(nrow(out)), function(i) {
    s <- out$sample[i]
    mine <- Filter(function(u) is.null(u$sample) || is.na(u$sample) || identical(u$sample, s), units)
    files <- unlist(lapply(mine, function(u) u$metadata_files), recursive = FALSE)
    urls <- vapply(files, function(f) f$url, character(1))
    files <- files[!duplicated(urls)]
    if (length(files) == 0L || is.na(out$path[i])) {
      return(NULL)
    }
    .counts_download(counts, unique(urls))
    obs <- data.frame(row.names = .fragment_barcodes(out$path[i]))
    obs <- .attach_unit_metadata(obs, counts, list(sample = s, metadata_files = files))
    if (ncol(obs) == 0L) {
      return(NULL)
    }
    obs[rowSums(!is.na(obs)) > 0L, , drop = FALSE]
  })
}

#' The distinct barcodes of a fragments file, in file order
#' @noRd
.fragment_barcodes <- function(path) {
  if (.gzip_tools(path, c("gzip", "awk"))) {
    cmd <- sprintf("gzip -dc %s | awk -F'\\t' '!/^#/ && !seen[$4]++ { print $4 }'", shQuote(path))
    return(system(cmd, intern = TRUE))
  }
  cols <- c("NULL", "NULL", "NULL", "character", "NULL")
  unique(utils::read.delim(path, header = FALSE, comment.char = "#", quote = "", colClasses = cols)[[1]])
}

#' Index each downloaded fragments file that has no index
#' @noRd
.index_fragments_tibble <- function(out) {
  todo <- which(!out$indexed & !is.na(out$path) & file.exists(out$path))
  if (length(todo) == 0L) {
    return(out)
  }
  if (!.has_rsamtools()) {
    cli::cli_warn("Install {.pkg Rsamtools} to index the fragments files.")
    return(out)
  }
  for (i in todo) {
    out$path[i] <- .index_fragments(out$path[i])
    out$indexed[i] <- TRUE
  }
  out
}

#' @noRd
.has_rsamtools <- function() requireNamespace("Rsamtools", quietly = TRUE)

#' Index a fragments file, sorting and recompressing it when tabix refuses it
#'
#' @return The path of the indexed file: `path`, or its sorted copy.
#' @noRd
.index_fragments <- function(path) {
  sorted <- paste0(sub("\\.gz$", "", path), ".sorted.gz")
  for (p in c(path, sorted)) {
    if (file.exists(paste0(p, ".tbi"))) {
      return(p)
    }
  }
  # tabix wants bgzip sorted by coordinate; CellRanger output is both.
  # A plain gzip file can pass without an error and leave no index.
  tryCatch(Rsamtools::indexTabix(path, format = "bed"), error = function(e) NULL)
  if (file.exists(paste0(path, ".tbi"))) {
    return(path)
  }
  plain <- paste0(sorted, ".tmp")
  on.exit(unlink(plain), add = TRUE)
  .sort_fragments(path, plain)
  Rsamtools::bgzip(plain, dest = sorted, overwrite = TRUE)
  Rsamtools::indexTabix(sorted, format = "bed")
  sorted
}

#' Write a fragments file sorted by chromosome, then start, uncompressed
#' @noRd
.sort_fragments <- function(src, dest) {
  if (.gzip_tools(src, c("sort", "gzip"))) {
    # the pipe reports only the exit of sort, so a damaged file is caught here
    if (system2("gzip", c("-t", shQuote(src)), stdout = FALSE, stderr = FALSE) != 0L) {
      cli::cli_abort("{.file {src}} is not a complete gzip file.")
    }
    # sort spills to disk beside the file, so the file need not fit in memory
    cmd <- sprintf(
      "gzip -dc %s | LC_ALL=C sort -k1,1 -k2,2n -T %s > %s",
      shQuote(src), shQuote(dirname(dest)), shQuote(dest)
    )
    if (system(cmd) != 0L) {
      cli::cli_abort("Sorting {.file {src}} failed.")
    }
    return(invisible(dest))
  }
  .sort_fragments_in_r(src, dest)
}

#' Sort a fragments file in memory; the fallback where no sort is on the PATH
#' @noRd
.sort_fragments_in_r <- function(src, dest) {
  rows <- utils::read.delim(src, header = FALSE, comment.char = "#", quote = "", colClasses = "character")
  rows <- rows[order(rows[[1]], as.numeric(rows[[2]]), method = "radix"), , drop = FALSE]
  utils::write.table(rows, dest, sep = "\t", quote = FALSE, row.names = FALSE, col.names = FALSE)
  invisible(dest)
}

#' @noRd
.find_fragments <- function(counts, sample = NULL, fallback_series = FALSE) {
  h <- .handle(counts)
  rows <- .counts_files(counts)
  all_frags <- rows[.is_fragments(rows$name), , drop = FALSE]
  if (nrow(all_frags) == 0L) {
    return(tibble::tibble(
      sample = character(), file = character(), url = character(),
      indexed = logical(), path = character()
    ))
  }
  hits <- if (is.null(sample)) {
    all_frags
  } else {
    want <- toupper(trimws(as.character(sample)))
    sub <- all_frags[!is.na(all_frags$sample) & toupper(all_frags$sample) %in% want, , drop = FALSE]
    if (nrow(sub) == 0L && isTRUE(fallback_series)) {
      all_frags[is.na(all_frags$sample), , drop = FALSE]
    } else {
      sub
    }
  }
  if (nrow(hits) == 0L) {
    return(tibble::tibble(
      sample = character(), file = character(), url = character(),
      indexed = logical(), path = character()
    ))
  }
  tbi_plain <- paste0(hits$url, ".tbi") %in% rows$url
  tbi_gz <- paste0(hits$url, ".tbi.gz") %in% rows$url
  cand_paths <- .dest_paths(hits$url, h$cache_dir)
  out <- tibble::tibble(
    sample = hits$sample, file = hits$name, url = hits$url,
    indexed = tbi_plain | tbi_gz,
    path = ifelse(file.exists(cand_paths), cand_paths, NA_character_)
  )
  out[order(out$sample, out$file), , drop = FALSE]
}

#' @noRd
.download_fragments_tibble <- function(counts, out) {
  h <- .handle(counts)
  rows <- .counts_files(counts)
  out$path <- .dest_paths(out$url, h$cache_dir)
  idx_urls <- character(0)
  idx_names <- character(0)
  for (i in which(out$indexed)) {
    plain_u <- paste0(out$url[i], ".tbi")
    if (plain_u %in% rows$url) {
      idx_urls <- c(idx_urls, plain_u)
      idx_names <- c(idx_names, paste0(basename(out$path[i]), ".tbi"))
    } else {
      idx_urls <- c(idx_urls, paste0(out$url[i], ".tbi.gz"))
      idx_names <- c(idx_names, paste0(basename(out$path[i]), ".tbi.gz"))
    }
  }
  .counts_download(counts, c(out$url, idx_urls), names = c(basename(out$path), idx_names))
  # GEO gzips .tbi into .tbi.gz. Decompress beside the fragments file for tabix
  for (nm in idx_names[endsWith(tolower(idx_names), ".tbi.gz")]) {
    gz_path <- file.path(h$cache_dir, nm)
    if (file.exists(gz_path)) .gunzip_beside(gz_path)
  }
  out
}

#' Stage decompressed SpaceRanger files under canonical names for Read10X_Image()
#' @noRd
.stage_spatial_dir <- function(counts, unit, files) {
  if (length(files) == 0L) {
    return(NULL)
  }
  canon <- .spatial_asset_name(files)
  valid <- !is.na(canon)
  files <- files[valid]
  canon <- canon[valid]
  if (!any(canon %in% c("tissue_positions_list.csv", "tissue_positions.csv", "tissue_positions.parquet"))) {
    return(NULL)
  }
  h <- .handle(counts)
  unit_bin <- .unit_bin_tag(unit)
  raw_id <- unit$sample %||% unit$label %||% "slice1"
  if (!is.na(unit_bin)) raw_id <- paste0(raw_id, "_", unit_bin)
  safe <- gsub("[^A-Za-z0-9._-]", "_", raw_id)
  stage <- file.path(h$cache_dir %||% tempdir(), paste0(safe, ".spatial"))
  dir.create(stage, recursive = TRUE, showWarnings = FALSE)
  for (i in seq_along(files)) {
    dst <- file.path(stage, canon[i])
    if (!file.exists(dst)) {
      plain <- tryCatch(.gunzip_beside(files[i]), error = function(e) files[i])
      file.copy(plain, dst, overwrite = FALSE)
    }
  }
  # Read10X_Image() reads csv. Visium HD ships parquet
  pq_p <- file.path(stage, "tissue_positions.parquet")
  csv_p <- file.path(stage, "tissue_positions.csv")
  if (file.exists(pq_p) && !file.exists(csv_p)) {
    tryCatch(.parquet_to_csv(pq_p, csv_p), error = function(e) NULL)
  }
  # Read10X_Image() needs commas. Some deposits are tab or space delimited
  for (pos_nm in c("tissue_positions.csv", "tissue_positions_list.csv")) {
    pos_p <- file.path(stage, pos_nm)
    if (file.exists(pos_p)) {
      line1 <- readLines(pos_p, n = 1L, warn = FALSE)
      if (length(line1) == 1L && !grepl(",", line1, fixed = TRUE)) {
        if (grepl("\t", line1, fixed = TRUE)) {
          lines <- gsub("\t", ",", readLines(pos_p, warn = FALSE), fixed = TRUE)
          writeLines(lines, pos_p)
        } else if (grepl("[[:space:]]+", trimws(line1))) {
          lines <- gsub("[[:space:]]+", ",", trimws(readLines(pos_p, warn = FALSE)))
          writeLines(lines, pos_p)
        }
      }
    }
  }
  stage
}

#' Attach SpaceRanger tissue_positions onto obs when deposited beside a unit
#' @noRd
.attach_spatial_metadata <- function(obs, unit, files) {
  pos_files <- files[.is_spatial_positions(files)]
  if (length(pos_files) == 0L) {
    return(obs)
  }
  for (path in pos_files) {
    pos <- tryCatch(.read_spatial_positions(path), error = function(e) NULL)
    if (!is.data.frame(pos) || nrow(pos) == 0L) next
    hit <- .locate_cells(rownames(obs), pos, unit$sample)
    if (!is.null(hit)) {
      obs <- .merge_obs_metadata(obs, pos, hit$key, hit$rows)
      break
    }
  }
  obs
}

#' Read all modalities of a single .h5mu unit into seqout_matrix objects
#' @noRd
.read_h5mu_unit_modalities <- function(counts, unit, max_cells = NULL, genes = NULL,
                                       annotated_only = FALSE) {
  .fetch_unit(counts, unit)
  path <- .unwrap_single_tar(.unit_paths(counts, unit$files[[1]]$url)[1])
  raw_mods <- tryCatch(.read_h5mu_modalities(path, label = unit$label), error = function(e) NULL)
  if (is.null(raw_mods) || length(raw_mods) < 2L) {
    return(NULL)
  }
  decided <- list(kind = "single_cell", evidence = "h5mu file")
  mats <- Map(function(parsed, mod_name) {
    m <- .finish_unit(
      counts, unit, parsed, decided,
      source = unit$files[[1]]$name, annotated_only = annotated_only
    )
    if (identical(mod_name, "rna")) m <- .keep_genes(m, genes)
    # the bind names each cell's sample, as it does for one file per modality
    .bind_units(list(m), labels = m$accession, keep_names = TRUE)
  }, raw_mods, names(raw_mods))
  mats <- .on_shared_cells(mats, max_cells)
  if (is.null(mats)) {
    return(NULL)
  }
  mats[.modal_order(names(mats))]
}

#' A named list of matrices, one per assay, plus optional fragments, for both converters
#'
#' The counts handle is resolved once, so the manifest is read once.
#' @noRd
.converter_input <- function(x, sample, max_cells, multimodal, sample_metadata,
                             fragments = FALSE, progress = NULL,
                             genes = NULL, gene_names = TRUE, join = "inner",
                             skip_failed = FALSE, annotated_only = FALSE,
                             con = .con()) {
  counts <- .counts_of(x, assay = if (isTRUE(multimodal)) NULL else "rna", con = con)
  counts <- .with_progress(counts, progress)
  resolved <- inherits(counts, "seqout_counts")
  # the selection is resolved here, once. Everything below takes the units
  units <- if (resolved) .select_units(counts, sample, skip_failed)
  first <- rlang::is_string(sample) && identical(toupper(trimws(sample)), "FIRST")
  if (resolved && first) {
    # NA for a series-level unit, which no sample accession names
    first_sample <- units[[1]]$sample
    sample <- if (is.null(first_sample) || is.na(first_sample)) units[[1]]$label else first_sample
  }
  sample_chr <- if (is.character(sample)) sample else NULL
  mods <- .maybe_modalities(
    counts, units, sample_chr, max_cells, multimodal,
    genes = genes, sample_metadata = sample_metadata,
    skip_failed = skip_failed, annotated_only = annotated_only
  )
  defer_genes <- is.null(mods) && isTRUE(multimodal) && !is.null(genes)
  if (is.null(mods)) {
    read_genes <- if (defer_genes) NULL else genes
    mods <- list(rna = if (resolved) {
      .units_as_seqout_matrix(
        counts, units,
        max_cells = max_cells, genes = read_genes,
        sample_metadata = sample_metadata, join = join,
        skip_failed = skip_failed, annotated_only = annotated_only
      )
    } else {
      # no counts table: x itself says what is wrong
      .as_seqout_matrix(
        x,
        sample = sample, max_cells = max_cells, genes = read_genes,
        sample_metadata = sample_metadata,
        skip_failed = skip_failed, annotated_only = annotated_only,
        con = con
      )
    })
  }
  combine_report <- mods[[1]]$combine_report
  if (isTRUE(sample_metadata)) {
    mods[[1]] <- .attach_sample_metadata(mods[[1]], counts)
  }
  if (isTRUE(multimodal)) {
    mods <- .expand_feature_types(mods)
  }
  if (defer_genes && "rna" %in% names(mods)) {
    mods$rna <- .keep_genes(mods$rna, genes)
  }
  # before the fragments, which can be a long download
  quiet_names <- isFALSE(progress) || (resolved && !.effective_progress(counts))
  if ("rna" %in% names(mods)) {
    if (isTRUE(gene_names)) {
      mods$rna <- .name_by_gene(mods$rna, quiet = quiet_names)
    } else {
      mods$rna <- .keep_gene_provenance(mods$rna)
    }
  }
  lead_mod <- mods$rna %||% mods[[1]]
  gene_provenance <- lead_mod$gene_provenance
  gene_annotation <- lead_mod$gene_annotation
  if (!is.null(combine_report) && !is.null(gene_provenance)) {
    if (isTRUE(lead_mod$gene_name_failed)) {
      combine_report <- .flag_gene_name_failure(combine_report)
    }
    combine_report$features$gene_provenance <- gene_provenance
  }
  frags <- NULL
  if (resolved) {
    found_frags <- tryCatch(
      .find_fragments(counts, sample = if (first) first_sample else sample_chr, fallback_series = TRUE),
      error = function(e) NULL
    )
    if (!is.null(found_frags) && nrow(found_frags) > 0L) {
      frags <- if (isTRUE(fragments)) {
        .index_fragments_tibble(.download_fragments_tibble(counts, found_frags))
      } else {
        found_frags
      }
    }
  }
  list(
    mods = mods,
    fragments = frags,
    combine_report = combine_report,
    gene_provenance = gene_provenance,
    gene_annotation = gene_annotation
  )
}

#' @noRd
.gene_name_cols <- c("symbol", "gene_name", "gene_names")

.ensure_gene_provenance <- function(m) {
  if (inherits(m$gene_provenance, "seqout_gene_provenance")) {
    return(m$gene_provenance)
  }
  lbl <- m$member_id %||% m$sample %||% m$accession %||% "unit1"
  if (length(lbl) != 1L || is.na(lbl) || !nzchar(lbl)) lbl <- "unit1"
  .init_gene_provenance(list(m), as.character(lbl))
}

.keep_gene_provenance <- function(m, status = "unchanged", source = NULL,
                                  failed = FALSE) {
  ids <- as.character(rownames(m$X))
  symbols <- .classify_feature_namespace(ids) %in% c("HGNC symbol", "MGI symbol")
  .set_gene_provenance(m, .finalize_gene_provenance(
    .ensure_gene_provenance(m),
    original_ids = ids, final_ids = ids, resolved_names = ids,
    status = rep(status, length(ids)),
    source_label = source %||% if (symbols) "already_symbols" else "kept_ids",
    failed = failed
  ))
}

#' Store gene provenance on a matrix and in its combine report
#' @noRd
.set_gene_provenance <- function(m, prov) {
  m$gene_provenance <- prov
  if (!is.null(m$combine_report)) {
    if (isTRUE(m$gene_name_failed)) {
      m$combine_report <- .flag_gene_name_failure(m$combine_report)
    }
    m$combine_report$features$gene_provenance <- prov
  }
  m
}

#' Name the features of a matrix by gene name
#'
#' Row names that are not Ensembl gene identifiers stay. The names come from
#' the symbol column of the files, and from genevintage when there is none.
#' Records the renaming in `m$gene_provenance`.
#' @noRd
.name_by_gene <- function(m, quiet = FALSE) {
  ids <- as.character(rownames(m$X))
  # no rows gives NaN, which is not a majority either
  if (!isTRUE(mean(grepl("^ENS[A-Z]*G[0-9]+", ids)) > 0.5)) {
    return(.keep_gene_provenance(m))
  }
  prov <- .ensure_gene_provenance(m)
  vnames <- names(m$var)
  matched <- vnames[match(.gene_name_cols, tolower(vnames), nomatch = 0L)]
  symbol <- if (length(matched) > 0L) m$var[[matched[1]]] else NULL
  if (is.null(symbol)) {
    # genevintage is optional and may be offline
    if (!requireNamespace("genevintage", quietly = TRUE)) {
      if (!isTRUE(quiet)) {
        cli::cli_inform(c(
          "Keeping Ensembl gene identifiers (the files give no symbol column).",
          i = "Install {.pkg genevintage} to resolve them with {.fn seqout_gene_names}."
        ))
      }
      m$gene_name_failed <- TRUE
      return(.keep_gene_provenance(m, status = "unmapped", source = "failed", failed = TRUE))
    }
    return(tryCatch(
      {
        res <- seqout_gene_names(m, quiet = quiet)
        if (is.data.frame(res$var) && nrow(res$var) == length(ids) && !"gene_id" %in% names(res$var)) {
          res$var$gene_id <- ids
        }
        last_audit <- utils::tail(res$gene_annotation, 1L)
        new_prov <- if (length(last_audit) > 0L) {
          last_audit <- last_audit[[1]]
          f <- last_audit$features
          .finalize_gene_provenance(
            prov,
            original_ids = f$original, final_ids = f$row_name,
            resolved_names = f$name, status = f$status,
            source_label = "genevintage", annotation = last_audit$annotation
          )
        } else {
          .finalize_gene_provenance(
            prov,
            original_ids = ids, final_ids = rownames(res$X),
            resolved_names = rownames(res$X),
            status = ifelse(rownames(res$X) != ids, "mapped", "unmapped"),
            source_label = "genevintage"
          )
        }
        .set_gene_provenance(res, new_prov)
      },
      error = function(e) {
        if (!isTRUE(quiet)) {
          cli::cli_warn(c(
            "Keeping Ensembl gene identifiers; {.fn seqout_gene_names} failed.",
            x = conditionMessage(e)
          ))
        }
        m$gene_name_failed <- TRUE
        .keep_gene_provenance(m, status = "unmapped", source = "failed", failed = TRUE)
      }
    ))
  }
  sym_col <- matched[1]
  symbol <- as.character(symbol)
  named <- !is.na(symbol) & nzchar(trimws(symbol))
  if (!any(named)) {
    m$gene_name_failed <- TRUE
    return(.keep_gene_provenance(m, status = "unmapped", source = "kept_ids"))
  }
  if (!"gene_id" %in% names(m$var)) {
    m$var$gene_id <- ids
  }
  resolved_names <- ifelse(named, symbol, ids)
  rows <- make.unique(resolved_names)
  status <- ifelse(named, "mapped", "unmapped")
  rownames(m$X) <- rows
  rownames(m$var) <- rows
  file_ann <- list(
    species = NA_character_,
    release = NA_character_,
    assembly = NA_character_,
    source = paste0("file_column:", sym_col),
    supplied_mapping = FALSE
  )
  m <- .set_gene_provenance(m, .finalize_gene_provenance(
    prov,
    original_ids = ids, final_ids = rows,
    resolved_names = resolved_names, status = status,
    source_label = "file_column", annotation = file_ann,
    symbol_col = sym_col
  ))
  m$gene_annotation <- c(m$gene_annotation, list(list(
    operation = "gene_names",
    annotation = file_ann,
    features = m$gene_provenance$features
  )))
  m
}

#' Split any modality that turns out to carry several feature classes
#'
#' A 10x multiome can carry several feature classes under one filename.
#' CellRanger feature classes take precedence. Existing class matrices are kept.
#' @noRd
.expand_feature_types <- function(mods) {
  out <- list()
  for (nm in names(mods)) {
    parts <- .split_feature_types(mods[[nm]])
    if (is.null(parts)) {
      if (is.null(out[[nm]])) out[[nm]] <- mods[[nm]]
      next
    }
    cli::cli_inform(
      "Splitting {nrow(mods[[nm]]$X)} features into {length(parts)} assay{?s} ({.val {names(parts)}})."
    )
    for (pn in names(parts)) {
      if (is.null(out[[pn]])) out[[pn]] <- parts[[pn]]
    }
  }
  out[.modal_order(names(out))]
}
