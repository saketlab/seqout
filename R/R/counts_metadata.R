#' Join deposited per-cell annotation tables onto a unit's observations
#'
#' Mirrors `python/src/seqout/counts_meta.py`: the same key detection, barcode
#' spellings and acceptance threshold.
#' @noRd
NULL

#' Two unrelated 10x libraries share about 1% of their barcodes by chance, so a
#' table has to cover more than that of the smaller side to count as this unit's.
#' @noRd
.min_coverage <- 0.05

# a cell barcode: 10x has 16 bases, Drop-seq and inDrop 12 or more
.barcode_core <- "[ACGTN]{12,}"
.barcode_tagged <- paste0("^(.*?)(", .barcode_core, ")(.*)$")

.sidecar_sample_cols <- c(
  "sample", "sample_id", "sampleid", "sample_name", "samplename",
  "specimen", "specimen_id", "patient", "patient_id", "donor", "donor_id",
  "subject", "subject_id", "library", "library_id", "batch", "batch_id",
  "orig.ident", "orig_ident", "dataset", "gsm", "accession", "id", "name",
  "row.names"
)

.clean_unit_ids <- function(sample) {
  if (is.null(sample) || length(sample) == 0L) {
    return(character(0))
  }
  ids <- trimws(as.character(sample))
  ids <- ids[!is.na(ids) & nzchar(ids)]
  unique(ids)
}

.unit_candidate_ids <- function(unit) {
  mid <- .member_sample_id(unit)
  stripped <- if (!is.na(mid) && grepl("^GSE[0-9]+[_-]", mid, ignore.case = TRUE)) {
    s <- sub("^GSE[0-9]+[_-]", "", mid, ignore.case = TRUE)
    if (nzchar(s)) s else NA_character_
  } else {
    NA_character_
  }
  .clean_unit_ids(c(unit$sample, mid, stripped))
}

#' Attach study-level sample sidecar columns (e.g. `*_sample_annotation.txt.gz`)
#' to a units tibble.
#' @noRd
.attach_units_sample_sidecar <- function(tbl, counts, units) {
  if (!is.data.frame(tbl) || nrow(tbl) == 0L || length(units) == 0L) {
    return(tbl)
  }
  meta_files <- unlist(lapply(units, function(u) u$metadata_files), recursive = FALSE)
  if (length(meta_files) > 0L) {
    urls <- vapply(meta_files, function(f) f$url, character(1))
    meta_files <- meta_files[!duplicated(urls)]
    urls <- unique(urls)
    tryCatch(.counts_download(counts, urls), error = function(e) NULL)
    paths <- .unit_paths(counts, urls)
    cache <- .handle(counts)$cache
    row_ids <- lapply(units, .unit_candidate_ids)
    # sample-level names first
    is_sample_name <- grepl("sample|clinical|patient|donor|pheno|pdata|coldata|design", tolower(basename(paths)))
    ord <- order(!is_sample_name)
    for (path in paths[ord]) {
      if (!file.exists(path)) next
      key <- paste0("sidecar\r", path)
      df <- cache[[key]] %||% tryCatch(.read_metadata_file(path), error = function(e) NULL)
      if (is.data.frame(df)) assign(key, df, envir = cache)
      if (!is.data.frame(df) || nrow(df) == 0L || ncol(df) < 2L) next
      # cell-level table
      if (nrow(df) > max(5000L, 20L * nrow(tbl))) next
      hit <- .match_units_to_sample_table(row_ids, df)
      if (is.null(hit)) next
      for (j in setdiff(seq_along(df), hit$key)) {
        nm <- names(df)[j]
        if (is.na(nm) || !nzchar(nm) || startsWith(nm, ".seqout_") || nm %in% names(tbl)) next
        val <- df[[j]][hit$rows]
        if (!is.list(val)) tbl[[nm]] <- val
      }
    }
  }
  tbl
}

#' Whether a column name says that the column identifies samples
#' @noRd
.is_sample_col <- function(names) {
  tolower(trimws(names)) %in% .sidecar_sample_cols
}

#' Lower-case values of a column that names each sample once, else NULL
#' @noRd
.sample_key_values <- function(v) {
  if (!(is.character(v) || is.factor(v))) {
    return(NULL)
  }
  vals <- tolower(trimws(as.character(v)))
  # barcodes make it a cell-level table
  if (any(grepl(.barcode_core, utils::head(vals, 50L), ignore.case = TRUE)) ||
    anyNA(vals) || !all(nzchar(vals)) || anyDuplicated(vals)) {
    return(NULL)
  }
  vals
}

#' Match a list of per-unit candidate IDs against a unique-key column in `df`
#' @noRd
.match_units_to_sample_table <- function(row_ids, df) {
  in_hint <- .is_sample_col(names(df))
  for (j in order(!in_hint)) {
    vals <- .sample_key_values(df[[j]])
    if (is.null(vals)) next
    matched <- vapply(row_ids, function(cands) {
      if (length(cands) == 0L) {
        return(NA_integer_)
      }
      hits <- match(tolower(cands), vals)
      hits <- hits[!is.na(hits)]
      if (length(hits) > 0L) as.integer(hits[1]) else NA_integer_
    }, integer(1))
    n_hit <- sum(!is.na(matched))
    if (n_hit >= 1L && (n_hit >= ceiling(0.5 * length(row_ids)) || in_hint[j])) {
      return(list(key = j, rows = matched))
    }
  }
  NULL
}

#' Attach a unit's sidecar tables onto its `obs`
#'
#' The table that covers the most cells joins first, so a sibling library's
#' table cannot claim a column through chance barcode collisions.
#' Sample-level tables join last, by sample ID.
#' @noRd
.attach_unit_metadata <- function(obs, counts, unit) {
  urls <- vapply(unit$metadata_files, function(f) f$url, character(1))
  paths <- .unit_paths(counts, urls)
  unit_ids <- .unit_candidate_ids(unit)
  found <- list()
  unmatched <- list()
  # a series-level table is attached to every unit
  cache <- .handle(counts)$cache
  for (path in paths[file.exists(paths)]) {
    key <- paste0("sidecar\r", path)
    df <- cache[[key]] %||% tryCatch(.read_metadata_file(path), error = function(e) {
      cli::cli_warn("Skipping unreadable metadata file {.file {basename(path)}}: {conditionMessage(e)}")
      NULL
    })
    if (is.data.frame(df)) assign(key, df, envir = cache)
    if (!is.data.frame(df) || nrow(df) == 0 || ncol(df) == 0) next
    hit <- .locate_cells(rownames(obs), df, unit_ids, cache = cache, path = path)
    if (!is.null(hit)) {
      found[[length(found) + 1L]] <- c(hit, list(df = df, file = basename(path)))
    } else {
      unmatched[[length(unmatched) + 1L]] <- list(df = df, file = basename(path))
    }
  }
  joins <- list()
  cell_annotated <- rep(FALSE, nrow(obs))
  for (hit in found[order(-vapply(found, function(h) h$n, numeric(1)))]) {
    obs <- .merge_obs_metadata(obs, hit$df, hit$key, hit$rows)
    cell_annotated <- cell_annotated | !is.na(hit$rows)
    joins[[length(joins) + 1L]] <- list(
      file = hit$file,
      level = "cell",
      matched = as.integer(hit$n),
      total = as.integer(nrow(obs)),
      coverage_pct = if (nrow(obs) > 0L) 100 * hit$n / nrow(obs) else 0
    )
  }
  for (entry in unmatched) {
    shit <- .locate_sample_sidecar(obs, entry$df, unit_ids)
    if (!is.null(shit)) {
      obs <- .merge_obs_metadata(obs, entry$df, shit$key, shit$rows)
      joins[[length(joins) + 1L]] <- list(
        file = entry$file,
        level = "sample",
        matched = as.integer(shit$n),
        total = as.integer(nrow(obs)),
        coverage_pct = if (nrow(obs) > 0L) 100 * shit$n / nrow(obs) else 0
      )
    }
  }
  if (length(joins) > 0L) {
    attr(obs, ".seqout_sidecar_joins") <- joins
  }
  if (any(cell_annotated)) {
    attr(obs, ".seqout_cell_annotated") <- cell_annotated
  }
  obs
}

.id_col_names <- c(
  "cell_id", "cellid", "entityid", "entity_id", "cell_index",
  "barcode", "barcodes", "spot_id"
)

#' Read a Parquet table via DuckDB (conditional Suggests check + CRAN-safe temp home)
#' @noRd
.read_parquet_file <- function(path) {
  .need("DBI", "Reading a Parquet file")
  .need("duckdb", "Reading a Parquet file")
  plain <- .gunzip_beside(path)
  .read_local_parquet(plain)
}

#' Export a Parquet table to CSV via DuckDB
#' @noRd
.parquet_to_csv <- function(src, dst) {
  .need("DBI", "Reading a Parquet file")
  .need("duckdb", "Reading a Parquet file")
  .copy_local_parquet(.gunzip_beside(src), dst)
}

#' Add a synthetic `<fov>_<cell_ID>` join column when CosMx fov + cell_ID exist
#' @noRd
.augment_cosmx_sidecar <- function(df) {
  if (!is.data.frame(df) || ncol(df) < 2L) {
    return(df)
  }
  low <- tolower(trimws(names(df)))
  fov_i <- match("fov", low, nomatch = 0L)
  cid_i <- match(c("cell_id", "cellid"), low, nomatch = 0L)
  cid_i <- cid_i[cid_i > 0L]
  if (fov_i > 0L && length(cid_i) > 0L) {
    df[[".seqout_fov_cell"]] <- paste0(df[[fov_i]], "_", df[[cid_i[1]]])
  }
  df
}

#' Read an annotation table with its row labels kept as an ordinary column
#'
#' The matrix decides which column holds the cell barcode.
#' @noRd
.read_metadata_file <- function(path) {
  low <- tolower(basename(path))
  stem <- .strip_compression(low)
  if (endsWith(stem, ".parquet")) {
    df <- .read_parquet_file(path)
  } else if (.ends_any(stem, c(".rds", ".rda", ".rdata"))) {
    obj <- .read_rds_object(path, frame = TRUE)
    df <- if (is.data.frame(obj)) obj else if (isS4(obj)) .s4_meta(obj)
    if (!is.data.frame(df)) {
      return(NULL)
    }
    # automatic row names are row numbers, which name no cell
    if (.row_names_info(df) > 0L) {
      # of two columns that name the cells equally well, the first is the key, as in Python
      labels <- rownames(df)
      df <- cbind(data.frame(row.names. = labels, stringsAsFactors = FALSE), df)
      names(df)[1] <- "row.names"
    }
  } else {
    con <- .open_maybe_gz(path)
    raw_lines <- readLines(con, n = 60L, warn = FALSE)
    close(con)
    # BD Rhapsody opens with "##" run lines. Blank lines count toward the banner
    banner <- sum(cumprod(!nzchar(trimws(raw_lines)) | startsWith(raw_lines, "##")))
    head_lines <- raw_lines[seq_along(raw_lines) > banner]
    head_lines <- utils::head(head_lines[nzchar(trimws(head_lines))], 20L)
    if (length(head_lines) < 2L) {
      return(NULL)
    }
    # "None" and "N/A" are labels submitters use. Only NA is missing
    sep <- .sniff_sidecar_sep(head_lines)
    split_one <- function(line) {
      if (nzchar(sep)) {
        gsub('^"|"$', "", strsplit(line, sep, fixed = TRUE)[[1]])
      } else {
        gsub('^"|"$', "", strsplit(trimws(line), "[[:space:]]+")[[1]])
      }
    }
    row1 <- split_one(head_lines[1])
    row2 <- split_one(head_lines[2])
    first <- if (length(row1) >= 1L) row1[1] else ""
    bare <- grepl(.barcode_core, first)
    read_table <- function(con, ...) {
      utils::read.delim(
        con,
        # a first line that opens with a barcode is a cell, not a header
        header = !bare, skip = banner,
        sep = sep, row.names = NULL, check.names = FALSE,
        stringsAsFactors = FALSE, na.strings = c("NA", ""), quote = "\"", ...
      )
    }
    # a number rounds MERSCOPE EntityIDs and drops the zeros at the start
    first_data <- if (bare) first else if (length(row2) >= 1L) row2[1] else ""
    con <- .open_maybe_gz(path)
    on.exit(close(con), add = TRUE)
    df <- if (grepl("^([0-9]{15,}|0[0-9]+)$", first_data)) {
      # only column 1 is read as character
      n_cols <- max(length(row1), length(row2))
      # A header that starts with sep has one fewer header token only in write.table. read.delim aligns
      cc <- c("character", rep(NA_character_, max(0L, n_cols - 1L)))
      tryCatch(
        read_table(con, colClasses = cc),
        error = function(e) {
          con2 <- .open_maybe_gz(path)
          on.exit(close(con2), add = TRUE)
          read_table(con2)
        }
      )
    } else {
      read_table(con)
    }
    if (bare && ncol(df) == 3L && is.numeric(df[[2]]) && is.numeric(df[[3]]) &&
      grepl("coord|location|position|spatial", low)) {
      names(df) <- c("barcode", "x", "y")
    }
  }
  rownames(df) <- NULL
  df <- df[, !duplicated(names(df)), drop = FALSE]
  .augment_cosmx_sidecar(df)
}

#' Delimiter that splits every line into the same number of fields
#'
#' `.sniff_sep()` takes the widest split, which lets the spaces in
#' "CD14 Mono" outvote the tabs of a two-column table. Whitespace is the last
#' resort here.
#' @noRd
.sniff_sidecar_sep <- function(lines) {
  seps <- c("\t", ",", ";")
  .best_sep(lines[-1], seps) %||% .best_sep(lines[1], seps) %||% ""
}

#' What one sidecar column offers as a key, kept between units
#'
#' A series-level table is matched against every unit. Each spelling of its
#' keys depends on the column alone, so it is worked out once and kept here.
#' Only the cell side and the choice of library tag depend on the unit.
#' @noRd
.key_cache <- function(keys) {
  kc <- new.env(parent = emptyenv())
  kc$keys <- as.character(keys)
  kc
}

#' One spelling of a column's keys, made the first time it is asked for
#' @noRd
.key_form <- function(kc, name, make) {
  if (!exists(name, envir = kc, inherits = FALSE)) {
    assign(name, make(kc$keys), envir = kc)
  }
  kc[[name]]
}

#' Rows of a multi-sample table that name the unit, per sample column
#' @noRd
.scope_df_to_unit_candidates <- function(df, unit_ids, cache = NULL, path = NULL) {
  if (length(unit_ids) == 0L || nrow(df) <= 1L) {
    return(list())
  }
  want <- tolower(unit_ids)
  out <- list()
  for (j in which(.is_sample_col(names(df)))) {
    v <- df[[j]]
    if (!(is.character(v) || is.factor(v))) next
    slot <- paste0("sidecar-low\r", path, "\r", j)
    low_vals <- if (is.environment(cache) && !is.null(path)) cache[[slot]]
    if (is.null(low_vals)) {
      low_vals <- tolower(trimws(as.character(v)))
      if (is.environment(cache) && !is.null(path)) assign(slot, low_vals, envir = cache)
    }
    idx <- which(!is.na(low_vals) & low_vals %in% want)
    if (length(idx) > 0L && length(idx) < nrow(df)) {
      out[[length(out) + 1L]] <- list(col = j, idx = idx)
    }
  }
  out
}

#' Non-empty library tags (`prefix\rsuffix`) around barcodes in `keys`
#' @noRd
.key_library_tags <- function(kc) {
  .key_form(kc, "key_tags", function(k) {
    k_chr <- as.character(k)
    k_chr[is.na(k_chr)] <- ""
    has_bc <- grepl(.barcode_tagged, k_chr, perl = TRUE)
    out <- rep(NA_character_, length(k_chr))
    if (!any(has_bc)) {
      return(out)
    }
    sub_k <- k_chr[has_bc]
    sides <- .barcode_sides(sub_k)
    has_tag <- nzchar(sides$prefix) | nzchar(sides$suffix)
    tags <- rep(NA_character_, length(sub_k))
    tags[has_tag] <- paste0(sides$prefix[has_tag], "\r", sides$suffix[has_tag])
    out[has_bc] <- tags
    out
  })
}

#' Whether the matched rows cover enough of the unit or library tag
#'
#' An unfiltered droplet matrix joins its few annotated cells in a multi-sample
#' table. A chance overlap with a sibling library stays below the threshold.
#' @noRd
.passes_scoped_coverage <- function(cells, kc, rows, hits, unit_ids) {
  if (hits <= 0L) {
    return(FALSE)
  }
  tags <- .key_library_tags(kc)
  matched_idx <- rows[!is.na(rows)]
  matched_tags <- tags[matched_idx]
  valid_tags <- matched_tags[!is.na(matched_tags)]
  if (length(valid_tags) < 0.9 * hits) {
    return(FALSE)
  }
  tab <- table(valid_tags)
  dom_tag <- names(tab)[which.max(tab)]
  n_dom_matched <- as.integer(tab[[dom_tag]])
  n_tag_total <- sum(!is.na(tags) & tags == dom_tag)
  if (n_tag_total <= 0L || n_tag_total >= length(kc$keys)) {
    return(FALSE)
  }
  parts <- strsplit(dom_tag, "\r", fixed = TRUE)[[1]]
  dom_pref <- tolower(parts[1] %||% "")
  dom_suff <- tolower(if (length(parts) >= 2L) parts[2] else "")
  want <- tolower(unit_ids)
  explicit_id <- (nzchar(dom_pref) && dom_pref %in% want) ||
    (nzchar(dom_suff) && dom_suff %in% want)
  # the cells carry the tag themselves
  matched_cells <- cells[!is.na(rows)]
  cell_tags_match <- FALSE
  if (!explicit_id && length(matched_cells) > 0L) {
    sample_cells <- utils::head(matched_cells, 200L)
    c_has <- grepl(.barcode_tagged, sample_cells, perl = TRUE)
    if (mean(c_has) >= 0.9) {
      sides <- .barcode_sides(sample_cells[c_has])
      cell_tags_match <- mean(tolower(paste0(sides$prefix, "\r", sides$suffix)) == paste0(dom_pref, "\r", dom_suff)) >= 0.9
    }
  }
  if (explicit_id || cell_tags_match) {
    needed_scoped <- max(1, ceiling(.min_coverage * min(length(cells), n_tag_total)))
    return(n_dom_matched >= needed_scoped)
  }
  # bare barcodes: the tag must cover half its rows and twice the runner-up
  cov <- n_dom_matched / n_tag_total
  if (length(cells) <= n_tag_total || n_tag_total < 5L || cov < 0.5) {
    return(FALSE)
  }
  core <- .key_form(kc, "bare_core", .bare_barcode)
  cell_core <- unique(stats::na.omit(.bare_barcode(cells)))
  in_cells <- !is.na(core) & !is.na(tags) & core %in% cell_core
  tag_totals <- table(tags[!is.na(tags)])
  other_tags <- names(tag_totals)[names(tag_totals) != dom_tag & tag_totals >= 5L]
  if (length(other_tags) == 0L) {
    return(TRUE)
  }
  hit_counts <- table(factor(tags[in_cells], levels = other_tags))
  second_cov <- max(as.numeric(hit_counts) / as.numeric(tag_totals[other_tags]))
  second_cov == 0 || cov >= 2 * second_cov
}

#' Column of `df` whose barcodes match `cells` best
#' @noRd
.locate_cells_direct <- function(cells, df, unit_ids = character(0),
                                 cache = NULL, path = NULL,
                                 exclude_cols = integer(0),
                                 allow_tag_scope = TRUE) {
  best <- NULL
  best_hits <- 0L
  needed <- max(1, ceiling(.min_coverage * min(length(cells), nrow(df))))
  for (j in setdiff(seq_along(df), exclude_cols)) {
    v <- df[[j]]
    # numeric columns join on row numbers, bar explicit cell/entity ID headers
    if (!(is.character(v) || is.factor(v) || tolower(names(df)[j]) %in% .id_col_names)) next
    slot <- paste0("sidecar-keys\r", path, "\r", j)
    kc <- if (is.environment(cache) && !is.null(path)) cache[[slot]]
    if (is.null(kc)) {
      kc <- .key_cache(v)
      if (is.environment(cache) && !is.null(path)) assign(slot, kc, envir = cache)
    }
    # a cell type column repeats its values, and a repeated value names no cell
    singles <- .key_form(kc, "singles", function(k) sum(!(duplicated(k) | duplicated(k, fromLast = TRUE))))
    if (singles == 0L) next
    if (singles < needed) {
      # below needed, only tagged barcodes can still match
      if (!allow_tag_scope || !any(grepl(.barcode_core, utils::head(kc$keys, 50L)))) next
    }
    rows <- .match_cell_ids(cells, kc$keys, unit_ids, kc = kc)
    n <- sum(!is.na(rows))
    if (n == 0L) next
    ok <- n >= needed || (allow_tag_scope && .passes_scoped_coverage(cells, kc, rows, n, unit_ids))
    if (ok && n > best_hits) {
      best <- list(key = j, rows = rows, n = n)
      best_hits <- n
    }
    if (best_hits == length(cells)) break
  }
  best
}

#' Find the column of `df` that names `cells`
#'
#' `cache` and `path` keep the key side of each column for the next unit.
#'
#' @return `NULL` when no column covers enough cells to be this unit's
#'   annotation. Otherwise the column index, each cell's row and the hit count.
#' @noRd
.locate_cells <- function(cells, df, sample = NULL, cache = NULL, path = NULL) {
  if (length(cells) == 0L || !is.data.frame(df) || nrow(df) == 0L || ncol(df) == 0L) {
    return(NULL)
  }
  unit_ids <- .clean_unit_ids(sample)
  # unit's rows first; sibling samples share barcodes
  scoped_candidates <- .scope_df_to_unit_candidates(df, unit_ids, cache = cache, path = path)
  for (cand in scoped_candidates) {
    sub_df <- df[cand$idx, , drop = FALSE]
    exclude <- if (ncol(df) > 1L) cand$col else integer(0)
    sub_hit <- .locate_cells_direct(
      cells, sub_df, unit_ids,
      exclude_cols = exclude, allow_tag_scope = FALSE
    )
    if (!is.null(sub_hit)) {
      full_rows <- rep(NA_integer_, length(cells))
      ok <- !is.na(sub_hit$rows)
      full_rows[ok] <- cand$idx[sub_hit$rows[ok]]
      return(list(key = sub_hit$key, rows = full_rows, n = sub_hit$n))
    }
  }
  .locate_cells_direct(cells, df, unit_ids, cache = cache, path = path, allow_tag_scope = TRUE)
}

#' Join a series-level sample annotation table (one row per sample) onto `obs`
#'
#' Matches a unique-key column of `df` to the unit's sample or member ID, or to
#' a sample column in `obs`.
#' @noRd
.locate_sample_sidecar <- function(obs, df, unit_ids = character(0)) {
  if (!is.data.frame(obs) || nrow(obs) == 0L ||
    !is.data.frame(df) || nrow(df) == 0L || ncol(df) < 2L) {
    return(NULL)
  }
  in_hint <- .is_sample_col(names(df))
  keys <- lapply(df, .sample_key_values)
  order_cols <- order(!in_hint)
  order_cols <- order_cols[!vapply(keys[order_cols], is.null, logical(1))]
  if (length(order_cols) == 0L) {
    return(NULL)
  }

  # one row names this unit
  want_ids <- tolower(.clean_unit_ids(unit_ids))
  for (j in order_cols) {
    if (nrow(df) == 1L && !in_hint[j]) next
    pos <- match(want_ids, keys[[j]])
    pos <- pos[!is.na(pos)]
    if (length(pos) > 0L) {
      return(list(key = j, rows = rep(pos[1], nrow(obs)), n = nrow(obs)))
    }
  }

  # pooled matrix: obs already has a sample column
  obs_hint <- .is_sample_col(names(obs))
  obs_vals <- lapply(obs, function(ov) {
    if (!(is.character(ov) || is.factor(ov))) {
      return(NULL)
    }
    vals <- tolower(trimws(as.character(ov)))
    uniq <- unique(vals[!is.na(vals) & nzchar(vals)])
    if (length(uniq) == 0L || (nrow(obs) > 1L && length(uniq) >= nrow(obs))) {
      return(NULL)
    }
    list(vals = vals, uniq = uniq)
  })
  for (j in order_cols) {
    for (i in order(!obs_hint)) {
      ov <- obs_vals[[i]]
      if (is.null(ov)) next
      if (length(ov$uniq) == 1L && !(in_hint[j] && obs_hint[i])) next
      if (mean(ov$uniq %in% keys[[j]]) >= 0.5) {
        rows <- match(ov$vals, keys[[j]])
        return(list(key = j, rows = rows, n = sum(!is.na(rows))))
      }
    }
  }
  NULL
}

#' Append the columns of `df` that `obs` lacks, aligned by `rows`
#'
#' A left join: cells the table does not name get `NA`, and rows that name no
#' cell are dropped.
#' @noRd
.merge_obs_metadata <- function(obs, df, key, rows) {
  for (j in setdiff(seq_along(df), key)) {
    nm <- names(df)[j]
    if (is.na(nm) || !nzchar(nm) || startsWith(nm, ".seqout_") || nm %in% names(obs)) next
    val <- df[[j]][rows]
    # a list column does not survive into meta.data
    if (!is.list(val)) obs[[nm]] <- val
  }
  obs
}

#' Row of each cell in `keys`, `NA` when absent
#'
#' A label that repeats on either side names more than one cell, so it
#' matches nothing.
#' @noRd
.cell_positions <- function(cells, keys) {
  .positions(cells, .blank_repeats(keys))
}

#' Keys with every repeated label blanked
#' @noRd
.blank_repeats <- function(keys) {
  keys[duplicated(keys) | duplicated(keys, fromLast = TRUE)] <- NA
  keys
}

#' `.cell_positions()` against keys that went through `.blank_repeats()`
#' @noRd
.positions <- function(cells, keys) {
  idx <- match(cells, keys, incomparables = NA)
  idx[duplicated(cells) | duplicated(cells, fromLast = TRUE)] <- NA
  idx
}

#' The bare barcode inside each label, `NA` where there is none
#' @noRd
.bare_barcode <- function(x) {
  x[is.na(x)] <- ""
  m <- regexpr(.barcode_core, x)
  out <- rep(NA_character_, length(x))
  out[m > 0] <- regmatches(x, m)
  out
}

#' Compare the bare barcode, for a table that wraps it in a library tag
#'
#' An integrated object names its cells "HC1_AAAC...-1" or "AAAC...-1_3" where
#' one library's matrix has "AAAC...-1". When the same barcode sits under two
#' tags the tags are libraries, and only the tag that names the most of these
#' cells is compared: the rows of another library match by chance.
#' @noRd
.by_library_tag <- function(cells, keys, kc = .key_cache(keys)) {
  side <- .key_form(kc, "library", function(k) {
    core <- .bare_barcode(k)
    if (all(is.na(core))) {
      return(list())
    }
    # the tags matter only when one barcode sits under two of them
    tag <- if (anyDuplicated(core[!is.na(core)])) {
      paste0(sub(.barcode_tagged, "\\1", k, perl = TRUE), "\r", sub(.barcode_tagged, "\\3", k, perl = TRUE))
    }
    list(core = core, tag = tag)
  })
  core <- side$core
  if (is.null(core)) {
    return(NULL)
  }
  cell_core <- .bare_barcode(cells)
  if (!is.null(side$tag)) {
    tag <- side$tag
    ours <- tag[!is.na(core) & core %in% cell_core]
    if (!length(ours)) {
      return(NULL)
    }
    # first-seen order among equals, as pandas' value_counts(sort = FALSE) keeps
    counts <- table(factor(ours, levels = unique(ours)))
    core[tag != names(counts)[which.max(counts)]] <- NA
  }
  list(cell_core, core)
}

#' The tags before and after each barcode
#' @noRd
.barcode_sides <- function(x) {
  # past the GEM well CellRanger appends
  suffix <- sub("^-[0-9]+", "", sub(.barcode_tagged, "\\3", x, perl = TRUE))
  list(
    prefix = sub("[_.:-]+$", "", sub(.barcode_tagged, "\\1", x, perl = TRUE)),
    suffix = gsub("^[_.:-]+|[_.:-]+$", "", suffix)
  )
}

#' The tag a pooled matrix puts around each barcode, when it has several
#'
#' One matrix for a whole series names its cells "OP10_AAAC...-1" or
#' "AAAC...-1_3": the tag is the only record of which library a cell is from.
#' `NULL` unless every cell has one and the tags group the cells.
#' @noRd
.library_tags <- function(cells) {
  cells <- as.character(cells)
  if (!length(cells) || !all(grepl(.barcode_tagged, cells, perl = TRUE))) {
    return(NULL)
  }
  for (tags in .barcode_sides(cells)) {
    n <- length(unique(tags))
    if (all(nzchar(tags)) && n > 1L && n <= length(tags) %/% 2L) {
      return(tags)
    }
  }
  NULL
}

#' Match cell barcodes against sidecar keys
#'
#' Spellings run from exact to loose. In an aggregated table a few of library
#' 2's barcodes occur by chance as library 1's, and with the GSM prefix
#' stripped another sample's rows match too. The strictest spelling that
#' reaches half of the best one's matches wins.
#'
#' Each spelling is a function, called in turn, so that one which names every
#' cell spares the looser ones. `kc` keeps the key side of each for the next
#' unit matched against the same column.
#' @noRd
.match_cell_ids <- function(cells, keys, sample = NULL, kc = .key_cache(keys)) {
  key <- function(name, make) .key_form(kc, name, make)
  blanked <- function(name, make) key(name, function(k) .blank_repeats(make(k)))
  as_given <- key("exact", .blank_repeats)
  exact <- .positions(cells, as_given)
  # every cell under the exact spelling: no looser one is built
  if (!anyNA(exact)) {
    return(exact)
  }
  no_gsm <- function() key("no_gsm", function(k) sub("^GSM[0-9]+[_-]", "", k))
  no_well <- function(x) sub("-[0-9]+$", "", x)
  dashed <- function(x) gsub(".", "-", x, fixed = TRUE)
  no_dcc <- function(x) sub("\\.dcc$", "", x, ignore.case = TRUE)
  no_slide <- function(x) sub("^c_[0-9]+_", "", x)
  has_dot <- function(x) any(grepl(".", x, fixed = TRUE))
  has_dcc <- function(x) any(grepl("\\.dcc$", x, ignore.case = TRUE))

  forms <- list()
  unit_ids <- .clean_unit_ids(sample)
  if (length(unit_ids) > 0L) {
    for (sid in unit_ids) {
      sid_forms <- lapply(
        list(c(sid, "_", ""), c(sid, "-", ""), c("", "_", sid), c("", "-", sid)),
        function(around) {
          force(around)
          function() {
            tagged <- if (nzchar(around[1])) {
              paste0(around[1], around[2], cells)
            } else {
              paste0(cells, around[2], around[3])
            }
            .positions(tagged, as_given)
          }
        }
      )
      forms <- c(forms, sid_forms)
    }
  }
  forms <- c(forms, list(
    function() {
      if (key("gsm_prefixed", function(k) !identical(no_gsm(), k))) {
        .positions(cells, key("no_gsm_blanked", function(k) .blank_repeats(no_gsm())))
      }
    },
    # some pipelines drop CellRanger's -1 suffix and others keep it
    function() .positions(no_well(cells), key("no_well", function(k) .blank_repeats(no_well(no_gsm())))),
    # R's make.names() turns the "-1" of a matrix header into ".1"
    function() {
      if (has_dot(cells) != key("has_dot", has_dot)) {
        .positions(dashed(cells), blanked("dashed", dashed))
      }
    },
    # NanoString GeoMx DSP sidecars often append ".dcc" to ROI scan IDs
    function() {
      if (has_dcc(cells) != key("has_dcc", has_dcc)) {
        .positions(no_dcc(cells), blanked("no_dcc", no_dcc))
      }
    },
    # NanoString CosMx AtoMx metadata prefixes "<fov>_<cell_ID>" with "c_<slide>_"
    function() {
      bare_cells <- no_slide(cells)
      if (!identical(bare_cells, cells) || key("slide_prefixed", function(k) !identical(no_slide(k), k))) {
        .positions(bare_cells, blanked("no_slide", no_slide))
      }
    },
    function() {
      form <- .by_library_tag(cells, keys, kc)
      if (!is.null(form)) .cell_positions(form[[1]], form[[2]])
    }
  ))
  tried <- list(exact)
  hits <- sum(!is.na(exact))
  for (form in forms) {
    idx <- form()
    if (is.null(idx)) next
    tried[[length(tried) + 1L]] <- idx
    hits <- c(hits, sum(!is.na(idx)))
    if (hits[length(hits)] == length(cells)) break
  }
  tried[[which(2 * hits >= max(hits))[1]]]
}

.spatial_cols <- c(
  "barcode", "in_tissue", "array_row", "array_col",
  "pxl_row_in_fullres", "pxl_col_in_fullres"
)

#' Read a 10x SpaceRanger tissue_positions file (v1 headerless, v2 CSV, or HD Parquet)
#' @noRd
.read_spatial_positions <- function(path) {
  if (endsWith(.strip_compression(tolower(path)), ".parquet")) {
    return(.read_parquet_file(path))
  }
  con <- .open_maybe_gz(path)
  first <- c(readLines(con, n = 1L, warn = FALSE), "")[1]
  close(con)
  headerless <- nzchar(trimws(first)) && !startsWith(tolower(trimws(first)), "barcode")
  con <- .open_maybe_gz(path)
  on.exit(close(con), add = TRUE)
  df <- utils::read.csv(con, header = !headerless, stringsAsFactors = FALSE, check.names = FALSE)
  if (headerless && ncol(df) == length(.spatial_cols)) {
    names(df) <- .spatial_cols
  }
  df
}
