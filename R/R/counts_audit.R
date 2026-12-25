#' Audit of units before they are combined
#'
#' Mirrors `python/src/seqout/counts_audit.py`.
#' @noRd
NULL

#' Metadata axes and their column synonyms
#' @noRd
.audit_metadata_axes <- list(
  donor = list(
    exact = c(
      "donor", "donor_id", "donorid", "patient", "patient_id", "patientid",
      "subject", "subject_id", "subjectid", "individual", "individual_id",
      "participant", "participant_id", "case", "case_id", "orig_ident",
      "mouse", "mouse_id", "animal", "animal_id"
    ),
    tokens = c("donor", "patient", "subject", "individual", "participant")
  ),
  batch = list(
    exact = c(
      "batch", "batch_id", "batchid", "library", "library_id", "libraryid",
      "run", "run_id", "run_accession", "lane", "pool", "gem_group",
      "seq_batch", "sequencing_batch", "sequencing_run", "chemistry_batch",
      "chip", "flowcell", "batch_effect"
    ),
    tokens = c("batch", "library", "lane", "flowcell", "run")
  ),
  tissue = list(
    exact = c(
      "tissue", "tissue_type", "tissue_site", "tissue_primary_site",
      "tissue_site_type", "organ", "anatomic_site", "original_anatomic_site",
      "anatomic_location", "anatomic_location_of_scrna_seq_specimen",
      "site", "region", "compartment", "source_name", "body_site", "biopsy_site"
    ),
    tokens = c("tissue", "organ", "anatomic", "site", "compartment")
  ),
  disease = list(
    exact = c(
      "disease", "disease_status", "disease_state", "condition", "diagnosis",
      "phenotype", "status", "group", "treatment", "clinical_status",
      "hpv_status", "tumor_status", "pathology", "cancer_type", "genotype"
    ),
    tokens = c("disease", "condition", "diagnosis", "phenotype", "treatment", "pathology")
  ),
  sex = list(
    exact = c("sex", "gender", "biological_sex", "inferred_sex", "donor_sex", "patient_sex"),
    tokens = c("sex", "gender")
  ),
  age = list(
    exact = c(
      "age", "age_years", "age_days", "patient_age", "donor_age",
      "development_stage", "developmental_stage", "timepoint", "time_point"
    ),
    tokens = c("age")
  ),
  platform = list(
    exact = c(
      "platform", "platform_ref", "platform_id", "assay", "assay_type",
      "assay_category", "technology", "chemistry", "library_strategy",
      "instrument", "instrument_model", "seq_platform", "sequencing_platform"
    ),
    tokens = c("platform", "assay", "chemistry", "technology", "instrument")
  )
)

#' Normalise a metadata column name into lowercase snake tokens
#' @noRd
.norm_col_name <- function(x) {
  out <- gsub("[^a-z0-9]+", "_", tolower(trimws(as.character(x))))
  gsub("^_+|_+$", "", out)
}

.classify_meta_axis <- function(col_name) {
  norm <- .norm_col_name(col_name)
  if (!nzchar(norm)) {
    return(NA_character_)
  }
  # exact names first: library_strategy is platform, not batch
  for (axis in names(.audit_metadata_axes)) {
    if (norm %in% .audit_metadata_axes[[axis]]$exact) {
      return(axis)
    }
  }
  toks <- strsplit(norm, "_", fixed = TRUE)[[1]]
  # platform before batch, for library_strategy and assay_run
  for (axis in c("platform", "donor", "batch", "tissue", "disease", "sex", "age")) {
    if (any(toks %in% .audit_metadata_axes[[axis]]$tokens)) {
      return(axis)
    }
  }
  NA_character_
}

#' Namespace of a unit's feature IDs
#'
#' Returns `"Ensembl ENSG"`, `"Ensembl ENSMUSG"` or `"Ensembl"`, with
#' `" (versioned)"` or `" (mixed versioned)"` where it applies, or
#' `"HGNC symbol"`, `"MGI symbol"`, `"genomic_peaks"`, `"mixed"`, `"other"` or
#' `"empty"`.
#' @noRd
.classify_feature_namespace <- function(ids) {
  ids <- trimws(as.character(ids))
  ids <- ids[!is.na(ids) & nzchar(ids)]
  n <- length(ids)
  if (n == 0L) {
    return("empty")
  }
  # make.unique suffixes go; Ensembl versions stay
  ensg_ver <- grepl("^ENSG[0-9]{6,}\\.[0-9]+$", ids)
  ensg_plain <- grepl("^ENSG[0-9]{6,}$", ids)
  ensmusg_ver <- grepl("^ENSMUSG[0-9]{6,}\\.[0-9]+$", ids)
  ensmusg_plain <- grepl("^ENSMUSG[0-9]{6,}$", ids)
  ens_other_ver <- !ensg_ver & !ensmusg_ver & grepl("^ENS[A-Z]+G[0-9]{6,}\\.[0-9]+$", ids)
  ens_other_plain <- !ensg_plain & !ensmusg_plain & grepl("^ENS[A-Z]+G[0-9]{6,}$", ids)
  any_ens <- ensg_ver | ensg_plain | ensmusg_ver | ensmusg_plain | ens_other_ver | ens_other_plain

  peaks <- !any_ens & grepl("^(chr)?[0-9A-Za-z_]+[:-][0-9]+-[0-9]+$", ids)
  # includes C1orf112-style ORFs
  hgnc <- !any_ens & !peaks & grepl(
    "^([A-Z][A-Z0-9.-]*|C[0-9XY]+orf[0-9]+[A-Z0-9.-]*|MT-[A-Z0-9.-]+|[A-Z0-9-]+-C[0-9XY]+orf[0-9]+)$",
    ids
  )
  # includes B2m, H2-Ab1, Riken, Gm and mt- genes
  mgi <- !any_ens & !peaks & !hgnc & grepl(
    "^([A-Z][0-9-]*[a-z][A-Za-z0-9.-]*|mt-[A-Za-z0-9.-]+|[0-9]{4,}[A-Za-z0-9]+Rik[0-9]*|Gm[0-9]+)$",
    ids
  )

  f_ens <- mean(any_ens)
  f_peak <- mean(peaks)
  f_hgnc <- mean(hgnc)
  f_mgi <- mean(mgi)

  if (f_peak >= 0.5) {
    return("genomic_peaks")
  }
  # CellRanger GRCh38 references name lncRNAs by ENSG id
  if ((f_ens >= 0.35 && (f_hgnc + f_mgi) >= 0.35) || (f_hgnc >= 0.25 && f_mgi >= 0.25)) {
    return("mixed")
  }
  if (f_ens >= 0.5) {
    n_ensg <- sum(ensg_ver | ensg_plain)
    n_ensmusg <- sum(ensmusg_ver | ensmusg_plain)
    if (n_ensg >= n_ensmusg && n_ensg > 0L) {
      n_v <- sum(ensg_ver)
      if (n_v == 0L) {
        return("Ensembl ENSG")
      }
      if (n_v == n_ensg) {
        return("Ensembl ENSG (versioned)")
      }
      return("Ensembl ENSG (mixed versioned)")
    }
    if (n_ensmusg > 0L) {
      n_v <- sum(ensmusg_ver)
      if (n_v == 0L) {
        return("Ensembl ENSMUSG")
      }
      if (n_v == n_ensmusg) {
        return("Ensembl ENSMUSG (versioned)")
      }
      return("Ensembl ENSMUSG (mixed versioned)")
    }
    n_ov <- sum(ens_other_ver)
    return(if (n_ov > 0L) "Ensembl (versioned)" else "Ensembl")
  }
  if (f_hgnc >= 0.5) {
    return("HGNC symbol")
  }
  if (f_mgi >= 0.5) {
    return("MGI symbol")
  }
  if ((f_ens + f_hgnc + f_mgi) >= 0.2) "mixed" else "other"
}

#' Count duplicate-symbol collisions in one unit
#' @noRd
.count_duplicate_symbols <- function(ids, var = NULL) {
  ids <- as.character(ids)
  raw_dup <- sum(duplicated(ids))
  # GENCODE clones (AC004556.1) are not make.unique copies
  non_ens <- !grepl("^ENS[A-Z]*G[0-9]{6,}\\.[0-9]+$", ids)
  suff_dup <- 0L
  if (any(non_ens)) {
    sub_ids <- ids[non_ens]
    base_ids <- sub("[.-][0-9]+$", "", sub_ids)
    has_suffix <- sub_ids != base_ids
    if (any(has_suffix)) {
      bare_set <- unique(sub_ids[!has_suffix])
      suff_dup <- sum(has_suffix & (base_ids %in% bare_set))
    }
  }
  var_dup <- 0L
  if (is.data.frame(var) && nrow(var) == length(ids)) {
    sym_col <- .find_symbol_col(var)
    if (!is.na(sym_col)) {
      sym <- trimws(as.character(var[[sym_col]]))
      sym <- sym[!is.na(sym) & nzchar(sym)]
      var_dup <- sum(duplicated(sym))
    }
  }
  as.integer(max(raw_dup, suff_dup, var_dup))
}

#' Scale and value type of one matrix, without densifying
#' @noRd
.matrix_scale_stats <- function(X) {
  n_cells <- as.integer(ncol(X))
  if (is.null(n_cells) || n_cells == 0L || nrow(X) == 0L) {
    return(list(
      n_cells = 0L, median_umi = NA_real_,
      is_integer_counts = TRUE,
      scale_class = "empty"
    ))
  }
  is_sp <- methods::is(X, "sparseMatrix")
  totals <- if (methods::is(X, "Matrix")) {
    Matrix::colSums(X, na.rm = TRUE)
  } else {
    colSums(X, na.rm = TRUE)
  }
  med_umi <- as.numeric(stats::median(totals, na.rm = TRUE))

  probe <- if (is_sp && methods::.hasSlot(X, "x")) {
    utils::head(as.numeric(X@x), 4096L)
  } else if (methods::is(X, "Matrix")) {
    nr <- min(nrow(X), 64L)
    nc <- min(ncol(X), 64L)
    as.numeric(as.matrix(X[seq_len(nr), seq_len(nc), drop = FALSE]))
  } else {
    nr <- min(nrow(X), 64L)
    nc <- min(ncol(X), 64L)
    as.numeric(X[seq_len(nr), seq_len(nc), drop = FALSE])
  }
  probe <- probe[is.finite(probe)]
  has_neg <- length(probe) > 0L && any(probe < 0)
  is_int <- length(probe) == 0L || (!has_neg && all(abs(probe - round(probe)) < 1e-6))

  scale_class <- if (has_neg) {
    "scaled_or_negative"
  } else if (!is_int) {
    "non_integer_normalized"
  } else if (is.finite(med_umi) && med_umi < 50) {
    "unfiltered_droplets"
  } else {
    "filtered_counts"
  }

  list(
    n_cells = n_cells,
    median_umi = med_umi,
    is_integer_counts = is_int,
    scale_class = scale_class
  )
}

#' Sort `obs` columns into matched, partial, naming drift and unavailable
#' @noRd
.reconcile_metadata <- function(x, labels) {
  n_units <- length(x)
  present_cols <- lapply(x, function(m) {
    obs <- m$obs
    if (!is.data.frame(obs) || nrow(obs) == 0L || ncol(obs) == 0L) {
      return(character(0))
    }
    # generated columns count only when filled
    keep <- vapply(obs, function(v) {
      if (is.list(v)) {
        return(FALSE)
      }
      if (is.character(v) || is.factor(v)) {
        chr <- trimws(as.character(v))
        any(!is.na(chr) & nzchar(chr))
      } else {
        any(!is.na(v))
      }
    }, logical(1))
    names(obs)[keep]
  })
  all_cols <- unique(unlist(present_cols, use.names = FALSE))
  col_axes <- stats::setNames(
    vapply(all_cols, .classify_meta_axis, character(1)),
    all_cols
  )

  matched_rows <- list()
  partial_rows <- list()
  for (col in all_cols) {
    in_unit <- vapply(present_cols, function(cols) col %in% cols, logical(1))
    n_p <- sum(in_unit)
    ax <- unname(col_axes[[col]])
    if (n_p == n_units) {
      matched_rows[[length(matched_rows) + 1L]] <- list(
        column = col, axis = ax, n_present = n_p, n_total = n_units
      )
    } else if (n_p > 0L) {
      partial_rows[[length(partial_rows) + 1L]] <- list(
        column = col, axis = ax, n_present = n_p, n_total = n_units,
        missing_units = paste(labels[!in_unit], collapse = ", ")
      )
    }
  }

  drift_rows <- list()
  seen_drift_keys <- character(0)
  # NULL when the same units carry every column
  drift_detail <- function(cols) {
    units <- lapply(cols, function(col) {
      labels[vapply(present_cols, function(cols) col %in% cols, logical(1))]
    })
    if (length(unique(units)) < 2L) {
      return(NULL)
    }
    paste(
      sprintf(
        "'%s' (%d/%d: %s)", cols, lengths(units), n_units,
        vapply(units, function(u) paste(utils::head(u, 3L), collapse = ", "), character(1))
      ),
      collapse = " vs "
    )
  }

  # axis synonyms: Sex vs gender
  for (axis in names(.audit_metadata_axes)) {
    axis_cols <- all_cols[!is.na(col_axes) & col_axes == axis]
    if (length(axis_cols) < 2L) next
    detail <- drift_detail(axis_cols)
    if (is.null(detail)) next
    drift_key <- paste0(axis, "\r", paste(sort(axis_cols), collapse = "\r"))
    seen_drift_keys <- c(seen_drift_keys, drift_key)
    drift_rows[[length(drift_rows) + 1L]] <- list(
      axis = axis,
      variants = paste(axis_cols, collapse = ", "),
      detail = detail
    )
  }

  # spelling variants: CellType vs cell_type
  skel <- gsub("[^a-z0-9]", "", tolower(all_cols))
  by_skel <- split(all_cols, skel)
  for (sk in names(by_skel)) {
    if (!nzchar(sk)) next
    variants <- by_skel[[sk]]
    if (length(variants) < 2L) next
    # already flagged by axis
    var_axes <- unique(stats::na.omit(unname(col_axes[variants])))
    if (length(var_axes) == 1L) {
      already <- any(startsWith(seen_drift_keys, paste0(var_axes, "\r")))
      if (already) next
    }
    detail <- drift_detail(variants)
    if (is.null(detail)) next
    drift_rows[[length(drift_rows) + 1L]] <- list(
      axis = if (length(var_axes) == 1L) var_axes else sk,
      variants = paste(variants, collapse = ", "),
      detail = detail
    )
  }

  present_axes <- unique(stats::na.omit(unname(col_axes)))
  unavailable <- setdiff(names(.audit_metadata_axes), present_axes)

  as_df <- function(rows, empty) {
    if (length(rows) == 0L) {
      return(empty)
    }
    do.call(rbind, lapply(rows, as.data.frame, stringsAsFactors = FALSE))
  }

  list(
    matched = as_df(
      matched_rows,
      data.frame(
        column = character(0), axis = character(0),
        n_present = integer(0), n_total = integer(0),
        stringsAsFactors = FALSE
      )
    ),
    partially_present = as_df(
      partial_rows,
      data.frame(
        column = character(0), axis = character(0),
        n_present = integer(0), n_total = integer(0),
        missing_units = character(0),
        stringsAsFactors = FALSE
      )
    ),
    naming_drift = as_df(
      drift_rows,
      data.frame(
        axis = character(0), variants = character(0), detail = character(0),
        stringsAsFactors = FALSE
      )
    ),
    unavailable = as.character(unavailable)
  )
}

.failed_units_df <- function(failed_units = NULL) {
  if (is.null(failed_units) || length(failed_units) == 0L) {
    return(data.frame(
      unit = character(0), sample = character(0),
      reason = character(0), cache_paths = character(0),
      stringsAsFactors = FALSE
    ))
  }
  data.frame(
    unit = vapply(failed_units, function(f) as.character(f$unit %||% NA_character_), character(1)),
    sample = vapply(failed_units, function(f) as.character(f$sample %||% NA_character_), character(1)),
    reason = vapply(failed_units, function(f) as.character(f$reason %||% NA_character_), character(1)),
    cache_paths = vapply(failed_units, function(f) {
      paste(as.character(f$paths %||% character(0)), collapse = ", ")
    }, character(1)),
    stringsAsFactors = FALSE
  )
}

#' Collect per-unit sidecar join summaries recorded during read
#' @noRd
.collect_sidecar_joins <- function(x, labels) {
  rows <- list()
  for (i in seq_along(x)) {
    joins <- x[[i]]$sidecar_joins
    if (!is.list(joins) || length(joins) == 0L) next
    for (j in joins) {
      rows[[length(rows) + 1L]] <- data.frame(
        unit = labels[i],
        file = as.character(j$file %||% NA_character_),
        level = as.character(j$level %||% "cell"),
        matched = as.integer(j$matched %||% 0L),
        total = as.integer(j$total %||% 0L),
        coverage_pct = round(as.numeric(j$coverage_pct %||% 0), 2),
        stringsAsFactors = FALSE
      )
    }
  }
  if (length(rows) == 0L) {
    return(data.frame(
      unit = character(0), file = character(0), level = character(0),
      matched = integer(0), total = integer(0), coverage_pct = numeric(0),
      stringsAsFactors = FALSE
    ))
  }
  do.call(rbind, rows)
}

#' Check whether units can be combined
#'
#' Compares the units' feature namespaces and overlap, donor, batch and clinical
#' columns, matrix scales, and the share of cells that deposited tables annotate.
#'
#' @param x A list of `seqout_matrix` objects.
#' @param labels One name per unit. Defaults to the list names, then the
#'   sample accessions.
#' @param join `"inner"` (default) or `"outer"`, matching [bind_counts()].
#' @param failed_units Records of the units that `skip_failed = TRUE` skipped.
#' @param quiet Print no summary and raise no warning.
#'
#' @return A `seqout_combine_report`, a list with
#'   `n_units_requested`, `n_units_combined`, `n_units_failed`, `join`,
#'   `warnings`, `features`, `metadata` and `units`.
#'
#' @export
#' @examples
#' a <- structure(
#'   list(
#'     X = matrix(1:6, nrow = 3, dimnames = list(c("TP53", "BRCA1", "ACTB"), c("c1", "c2"))),
#'     obs = data.frame(Sex = c("F", "F"), donor = c("D1", "D1"), row.names = c("c1", "c2")),
#'     var = data.frame(row.names = c("TP53", "BRCA1", "ACTB")),
#'     kind = "single_cell", fmt = "table"
#'   ),
#'   class = "seqout_matrix"
#' )
#' b <- structure(
#'   list(
#'     X = matrix(1:6, nrow = 3, dimnames = list(c("TP53", "BRCA1", "ACTB"), c("c3", "c4"))),
#'     obs = data.frame(gender = c("M", "M"), patient = c("P2", "P2"), row.names = c("c3", "c4")),
#'     var = data.frame(row.names = c("TP53", "BRCA1", "ACTB")),
#'     kind = "single_cell", fmt = "table"
#'   ),
#'   class = "seqout_matrix"
#' )
#' rep <- SeqoutCombineAudit(list(S1 = a, S2 = b), quiet = TRUE)
#' rep$metadata$naming_drift
seqout_combine_audit <- function(x, labels = NULL, join = c("inner", "outer"),
                                 failed_units = NULL, quiet = FALSE) {
  join <- match.arg(join)
  if (!is.list(x) || length(x) == 0L) {
    cli::cli_abort("{.arg x} must be a non-empty list of {.cls seqout_matrix} objects.")
  }
  x <- lapply(x, .check_seqout_matrix)
  labels <- .bind_labels(x, labels)
  report <- .build_combine_report(x, labels = labels, join = join, failed_units = failed_units)
  if (!isTRUE(quiet)) {
    .emit_combine_report(report, include_feature_drop_detail = TRUE)
  }
  report
}

#' @noRd
.gene_name_warning <- function(units) {
  sprintf(
    "Gene-name resolution incomplete or failed for %d unit(s): %s.",
    length(units), paste(utils::head(units, 5L), collapse = ", ")
  )
}

#' Record that naming the genes failed after the units were combined
#' @noRd
.flag_gene_name_failure <- function(report) {
  ns <- report$features$namespaces
  units <- union(
    report$features$gene_name_resolution_failed,
    names(ns)[startsWith(ns, "Ensembl")]
  )
  report$features$gene_name_resolution_failed <- units
  old <- startsWith(report$warnings, "Gene-name resolution")
  report$warnings <- c(report$warnings[!old], .gene_name_warning(units))
  report
}

#' Build the report, with no console output
#' @noRd
.build_combine_report <- function(x, labels, join = "inner", failed_units = NULL) {
  n_combined <- length(x)
  # a matrix that was itself combined counts as its units
  nested <- Map(function(m, label) {
    df <- m$combine_report$units$failed
    if (NROW(df) > 0L) df$unit <- paste0(label, "/", df$unit)
    df
  }, x, labels)
  failed_df <- do.call(rbind, c(unname(nested), list(.failed_units_df(failed_units))))
  n_failed <- nrow(failed_df)
  n_units <- sum(vapply(x, function(m) {
    as.integer(m$combine_report$n_units_combined %||% 1L)
  }, integer(1)))
  n_requested <- n_units + n_failed

  feature_lists <- lapply(x, function(m) rownames(m$X) %||% character(0))
  feature_sets <- lapply(feature_lists, unique)
  namespaces <- vapply(feature_lists, .classify_feature_namespace, character(1))
  names(namespaces) <- labels
  non_empty_ns <- unique(namespaces[namespaces != "empty"])
  namespace_mismatch <- length(non_empty_ns) > 1L

  shared_features <- if (n_combined > 0L) Reduce(intersect, feature_sets) else character(0)
  union_features <- if (n_combined > 0L) Reduce(union, feature_sets) else character(0)
  n_intersection <- length(shared_features)
  n_union <- length(union_features)

  n_features <- lengths(feature_sets)
  n_dropped <- if (identical(join, "inner")) as.integer(n_features - n_intersection) else integer(n_combined)
  pct_dropped <- ifelse(n_features > 0L, round(100 * n_dropped / n_features, 2), 0)
  n_dup_sym <- vapply(seq_along(x), function(i) {
    .count_duplicate_symbols(feature_lists[[i]], x[[i]]$var)
  }, integer(1))

  gene_failed <- labels[vapply(x, function(m) isTRUE(m$gene_name_failed), logical(1))]
  # some units resolved to symbols, others still Ensembl
  resolved_flag <- vapply(x, function(m) {
    is.data.frame(m$var) && "gene_id" %in% names(m$var)
  }, logical(1))
  still_ens <- startsWith(namespaces, "Ensembl")
  if (any(resolved_flag) && any(still_ens & !resolved_flag)) {
    gene_failed <- unique(c(gene_failed, labels[still_ens & !resolved_flag]))
  }

  symbol_conflicts <- .detect_symbol_conflicts(x, labels, shared_ids = shared_features)

  features_per_unit <- data.frame(
    unit = labels,
    namespace = unname(namespaces),
    n_features = as.integer(n_features),
    n_dropped = as.integer(n_dropped),
    pct_dropped = as.numeric(pct_dropped),
    n_duplicate_symbols = as.integer(n_dup_sym),
    stringsAsFactors = FALSE
  )

  metadata <- .reconcile_metadata(x, labels)

  scale_list <- lapply(x, function(m) .matrix_scale_stats(m$X))
  completeness <- data.frame(
    unit = labels,
    status = rep("combined", n_combined),
    n_cells = vapply(scale_list, function(s) s$n_cells, integer(1)),
    median_umi = round(vapply(scale_list, function(s) s$median_umi, numeric(1)), 2),
    is_integer_counts = vapply(scale_list, function(s) s$is_integer_counts, logical(1)),
    scale_class = vapply(scale_list, function(s) s$scale_class, character(1)),
    stringsAsFactors = FALSE
  )
  if (n_failed > 0L) {
    fail_rows <- data.frame(
      unit = failed_df$unit,
      status = rep("failed", n_failed),
      n_cells = rep(NA_integer_, n_failed),
      median_umi = rep(NA_real_, n_failed),
      is_integer_counts = rep(NA, n_failed),
      scale_class = rep("failed", n_failed),
      stringsAsFactors = FALSE
    )
    completeness <- rbind(completeness, fail_rows)
  }

  scale_anomalies <- character(0)
  meds <- vapply(scale_list, function(s) s$median_umi, numeric(1))
  ints <- vapply(scale_list, function(s) s$is_integer_counts, logical(1))
  non_empty <- vapply(scale_list, function(s) s$n_cells > 0L, logical(1))
  if (sum(non_empty) >= 2L) {
    if (any(ints[non_empty]) && any(!ints[non_empty])) {
      raw_u <- labels[non_empty & ints]
      norm_u <- labels[non_empty & !ints]
      scale_anomalies <- c(
        scale_anomalies,
        sprintf(
          "Mixed raw integer counts (%s) and non-integer/normalized matrices (%s).",
          paste(utils::head(raw_u, 3L), collapse = ", "),
          paste(utils::head(norm_u, 3L), collapse = ", ")
        )
      )
    }
    int_meds <- meds[non_empty & ints]
    int_labels <- labels[non_empty & ints]
    finite_idx <- is.finite(int_meds)
    if (sum(finite_idx) >= 2L) {
      low_idx <- which(finite_idx & int_meds < 50)
      high_idx <- which(finite_idx & int_meds > 1000)
      if (length(low_idx) > 0L && length(high_idx) > 0L) {
        scale_anomalies <- c(
          scale_anomalies,
          sprintf(
            "Mixed unfiltered droplets (median UMI < 50: %s) and filtered count matrices (median UMI > 1,000: %s).",
            paste(sprintf("%s (%.0f)", int_labels[utils::head(low_idx, 3L)], int_meds[utils::head(low_idx, 3L)]), collapse = ", "),
            paste(sprintf("%s (%.0f)", int_labels[utils::head(high_idx, 3L)], int_meds[utils::head(high_idx, 3L)]), collapse = ", ")
          )
        )
      }
    }
  }

  sidecar_joins <- .collect_sidecar_joins(x, labels)

  warnings <- character(0)
  if (n_failed > 0L) {
    warnings <- c(
      warnings,
      sprintf(
        "Partial cohort: combined %d/%d units (%d failed/skipped: %s).",
        n_units, n_requested, n_failed,
        paste(utils::head(failed_df$unit, 5L), collapse = ", ")
      )
    )
  }
  if (namespace_mismatch) {
    ns_groups <- split(labels, namespaces)
    ns_desc <- paste(
      vapply(names(ns_groups), function(ns) {
        sprintf("%s (%s)", ns, paste(utils::head(ns_groups[[ns]], 3L), collapse = ", "))
      }, character(1)),
      collapse = "; "
    )
    warnings <- c(
      warnings,
      sprintf("Feature namespace mismatch across units: %s.", ns_desc)
    )
  }
  if (length(gene_failed) > 0L) {
    warnings <- c(warnings, .gene_name_warning(gene_failed))
  }
  if (nrow(symbol_conflicts) > 0L) {
    ex <- paste(
      sprintf(
        "%s (%s)",
        utils::head(symbol_conflicts$gene_id, 3L),
        utils::head(symbol_conflicts$symbols, 3L)
      ),
      collapse = "; "
    )
    warnings <- c(
      warnings,
      sprintf(
        "Cross-sample gene-symbol disagreement for %d feature(s): %s.",
        nrow(symbol_conflicts), ex
      )
    )
  }
  if (identical(join, "inner") && any(pct_dropped > 10)) {
    heavy <- which(pct_dropped > 10)
    ord <- heavy[order(pct_dropped[heavy], decreasing = TRUE)]
    detail <- paste(
      vapply(utils::head(ord, 3L), function(i) {
        sprintf("%s loses %d (%.1f%%)", labels[i], n_dropped[i], pct_dropped[i])
      }, character(1)),
      collapse = ", "
    )
    warnings <- c(
      warnings,
      sprintf(
        "Feature intersection drops >10%% of features (%d shared of %d union): %s.",
        n_intersection, n_union, detail
      )
    )
  }
  if (nrow(metadata$naming_drift) > 0L) {
    for (k in seq_len(nrow(metadata$naming_drift))) {
      warnings <- c(
        warnings,
        sprintf(
          "Metadata naming drift for %s: %s.",
          metadata$naming_drift$axis[k], metadata$naming_drift$detail[k]
        )
      )
    }
  }
  if (length(scale_anomalies) > 0L) {
    warnings <- c(warnings, scale_anomalies)
  }

  structure(
    list(
      n_units_requested = as.integer(n_requested),
      n_units_combined = as.integer(n_units),
      n_units_failed = as.integer(n_failed),
      join = join,
      warnings = warnings,
      features = list(
        namespaces = namespaces,
        namespace_mismatch = namespace_mismatch,
        n_intersection = as.integer(n_intersection),
        n_union = as.integer(n_union),
        per_unit = features_per_unit,
        gene_name_resolution_failed = as.character(gene_failed),
        symbol_conflicts = symbol_conflicts
      ),
      metadata = metadata,
      units = list(
        completeness = completeness,
        failed = failed_df,
        scale_anomalies = scale_anomalies,
        sidecar_joins = sidecar_joins
      )
    ),
    class = c("seqout_combine_report", "list")
  )
}

#' Escape braces, which cli would interpolate
#' @noRd
.cli_escape <- function(x) {
  out <- gsub("{", "{{", x, fixed = TRUE)
  out <- gsub("}", "}}", out, fixed = TRUE)
  names(out) <- names(x)
  out
}

#' Print the summary and raise one warning for all hazards
#' @noRd
.emit_combine_report <- function(report, include_feature_drop_detail = FALSE) {
  f <- report$features
  m <- report$metadata
  u <- report$units

  ns_uniq <- unique(unname(f$namespaces[f$namespaces != "empty"]))
  ns_str <- if (length(ns_uniq) > 0L) paste(ns_uniq, collapse = " / ") else "unknown"
  dup_max <- if (nrow(f$per_unit) > 0L) {
    max(f$per_unit$n_duplicate_symbols, na.rm = TRUE)
  } else {
    0L
  }
  feat_line <- sprintf(
    "Features (%s): %d shared / %d union across %d unit(s)%s",
    ns_str, f$n_intersection, f$n_union, nrow(f$per_unit),
    if (dup_max > 0L) sprintf(" (up to %d duplicate-symbol collision(s)/unit)", dup_max) else ""
  )

  matched_str <- if (nrow(m$matched) > 0L) {
    paste(utils::head(m$matched$column, 8L), collapse = ", ")
  } else {
    "none"
  }
  partial_str <- if (nrow(m$partially_present) > 0L) {
    parts <- vapply(seq_len(min(5L, nrow(m$partially_present))), function(i) {
      sprintf(
        "%s (%d/%d; missing: %s)",
        m$partially_present$column[i],
        m$partially_present$n_present[i],
        m$partially_present$n_total[i],
        m$partially_present$missing_units[i]
      )
    }, character(1))
    paste(parts, collapse = "; ")
  } else {
    "none"
  }
  drift_str <- if (nrow(m$naming_drift) > 0L) {
    paste(sprintf("%s [%s]", m$naming_drift$axis, m$naming_drift$variants), collapse = "; ")
  } else {
    "none"
  }
  unavail_str <- if (length(m$unavailable) > 0L) {
    paste(m$unavailable, collapse = ", ")
  } else {
    "none"
  }

  lines <- c(
    sprintf(
      "Pre-combine cohort audit (%d/%d units combined, join = \"%s\"):",
      report$n_units_combined, report$n_units_requested, report$join
    ),
    "i" = feat_line,
    "v" = paste0("Metadata matched across all units: ", matched_str),
    "i" = paste0("Metadata partially present: ", partial_str)
  )
  if (nrow(m$naming_drift) > 0L) {
    lines <- c(lines, "!" = paste0("Metadata naming drift / synonyms: ", drift_str))
  }
  lines <- c(lines, "i" = paste0("Metadata not checked / unavailable: ", unavail_str))
  if (nrow(u$sidecar_joins) > 0L) {
    sc_parts <- vapply(seq_len(min(5L, nrow(u$sidecar_joins))), function(i) {
      sprintf(
        "%s [%s/%s: %d/%d (%.1f%%)]",
        u$sidecar_joins$unit[i],
        u$sidecar_joins$file[i],
        u$sidecar_joins$level[i],
        u$sidecar_joins$matched[i],
        u$sidecar_joins$total[i],
        u$sidecar_joins$coverage_pct[i]
      )
    }, character(1))
    more <- if (nrow(u$sidecar_joins) > 5L) sprintf(" (+%d more)", nrow(u$sidecar_joins) - 5L) else ""
    lines <- c(lines, "i" = paste0("Sidecar joins: ", paste(sc_parts, collapse = "; "), more))
  }
  cli::cli_inform(.cli_escape(lines))

  warn_items <- report$warnings
  extra_drop <- character(0)
  if (isTRUE(include_feature_drop_detail) &&
    identical(report$join, "inner") &&
    any(f$per_unit$n_dropped > 0L)) {
    dropped <- f$per_unit$n_dropped
    labels <- f$per_unit$unit
    worst <- order(dropped, decreasing = TRUE)[seq_len(min(3L, length(dropped)))]
    worst <- worst[dropped[worst] > 0L]
    detail <- paste0(labels[worst], " loses ", dropped[worst], collapse = ", ")
    extra_drop <- c(
      sprintf("The %d matrices do not share a feature space.", nrow(f$per_unit)),
      i = sprintf(
        "%d feature(s) common to all; binding on them drops up to %d per matrix (%s).",
        f$n_intersection, max(dropped), detail
      ),
      i = "Pass `strict = TRUE` to make this an error, or inspect `seqout_combine_report`."
    )
  }

  if (length(warn_items) > 0L || length(extra_drop) > 0L) {
    msg <- if (length(extra_drop) > 0L) {
      c(extra_drop, stats::setNames(warn_items, rep("!", length(warn_items))))
    } else {
      c(
        "Pre-combine cohort compatibility warning(s):",
        stats::setNames(warn_items, rep("!", length(warn_items))),
        i = "Inspect the structured report in `seqout_combine_report`."
      )
    }
    cli::cli_warn(.cli_escape(msg))
  }
  invisible(report)
}

#' @export
print.seqout_combine_report <- function(x, ...) {
  f <- x$features
  m <- x$metadata
  u <- x$units
  ns_uniq <- unique(unname(f$namespaces[f$namespaces != "empty"]))
  ns_str <- if (length(ns_uniq) > 0L) paste(ns_uniq, collapse = " / ") else "unknown"
  lines <- c(
    sprintf(
      "<seqout_combine_report> (%d/%d units combined, join = \"%s\")",
      x$n_units_combined, x$n_units_requested, x$join
    ),
    "i" = sprintf("Features (%s): %d shared / %d union", ns_str, f$n_intersection, f$n_union),
    "v" = paste0(
      "Matched metadata: ",
      if (nrow(m$matched) > 0L) paste(utils::head(m$matched$column, 8L), collapse = ", ") else "none"
    ),
    "i" = paste0(
      "Partially present: ",
      if (nrow(m$partially_present) > 0L) {
        paste(sprintf("%s (%d/%d)", m$partially_present$column, m$partially_present$n_present, m$partially_present$n_total), collapse = ", ")
      } else {
        "none"
      }
    ),
    "i" = paste0(
      "Naming drift: ",
      if (nrow(m$naming_drift) > 0L) paste(m$naming_drift$axis, collapse = ", ") else "none"
    ),
    "i" = paste0(
      "Not checked / unavailable: ",
      if (length(m$unavailable) > 0L) paste(m$unavailable, collapse = ", ") else "none"
    )
  )
  if (length(x$warnings) > 0L) {
    lines <- c(lines, stats::setNames(x$warnings, rep("!", length(x$warnings))))
  }
  if (nrow(u$failed) > 0L) {
    lines <- c(lines, "x" = paste0("Failed units: ", paste(u$failed$unit, collapse = ", ")))
  }
  cli::cli_inform(.cli_escape(lines))
  invisible(x)
}


#' First deposited gene-symbol column in `var`, or NA_character_
#' @noRd
.find_symbol_col <- function(var) {
  if (!is.data.frame(var)) {
    return(NA_character_)
  }
  names(var)[match(.gene_name_cols, tolower(names(var)), nomatch = 0L)][1]
}

#' Detect features whose deposited symbol disagrees across units
#' @noRd
.detect_symbol_conflicts <- function(x, labels, shared_ids = NULL) {
  empty <- data.frame(
    gene_id = character(0), symbols = character(0), units = character(0),
    stringsAsFactors = FALSE
  )
  if (length(x) < 2L) {
    return(empty)
  }
  sym_cols <- vapply(x, function(m) .find_symbol_col(m$var), character(1))
  with_sym <- which(!is.na(sym_cols))
  if (length(with_sym) < 2L) {
    return(empty)
  }
  id_lists <- lapply(with_sym, function(i) {
    m <- x[[i]]
    if (is.data.frame(m$var) && "gene_id" %in% names(m$var)) {
      as.character(m$var$gene_id)
    } else {
      as.character(rownames(m$X))
    }
  })
  common_ids <- if (!is.null(shared_ids) && length(shared_ids) > 0L) {
    shared_ids[shared_ids %in% Reduce(intersect, id_lists)]
  } else {
    Reduce(intersect, id_lists)
  }
  if (length(common_ids) == 0L) {
    return(empty)
  }

  mat <- matrix(NA_character_, nrow = length(common_ids), ncol = length(with_sym))
  for (j in seq_along(with_sym)) {
    i <- with_sym[j]
    ids <- id_lists[[j]]
    syms <- trimws(as.character(x[[i]]$var[[sym_cols[i]]]))
    syms[!nzchar(syms)] <- NA_character_
    pos <- match(common_ids, ids)
    mat[, j] <- syms[pos]
  }
  # first non-NA symbol per row
  ref <- mat[, 1]
  conflict <- rep(FALSE, length(common_ids))
  for (j in seq_len(ncol(mat))[-1]) {
    col_j <- mat[, j]
    fill <- is.na(ref) & !is.na(col_j)
    if (any(fill)) ref[fill] <- col_j[fill]
    diff_j <- !is.na(ref) & !is.na(col_j) & col_j != ref
    if (any(diff_j)) conflict <- conflict | diff_j
  }
  if (!any(conflict)) {
    return(empty)
  }
  idx <- which(conflict)
  sym_lbls <- labels[with_sym]
  rows <- lapply(idx, function(r) {
    vals <- mat[r, ]
    ok <- !is.na(vals)
    by_sym <- split(sym_lbls[ok], vals[ok])
    data.frame(
      gene_id = common_ids[r],
      symbols = paste(sprintf("'%s'", names(by_sym)), collapse = " vs "),
      units = paste(
        vapply(names(by_sym), function(s) {
          sprintf("%s: %s", s, paste(utils::head(by_sym[[s]], 3L), collapse = ","))
        }, character(1)),
        collapse = "; "
      ),
      stringsAsFactors = FALSE
    )
  })
  do.call(rbind, rows)
}

#' Per-sample gene-name provenance, before the rename
#' @noRd
.init_gene_provenance <- function(x, labels) {
  rows <- list()
  prior_conflicts <- list()
  for (i in seq_along(x)) {
    m <- x[[i]]
    lbl <- as.character(labels[i])
    # already combined: keep its per-sample rows
    if (inherits(m$gene_provenance, "seqout_gene_provenance") &&
      is.data.frame(m$gene_provenance$per_sample) &&
      nrow(m$gene_provenance$per_sample) > 0L) {
      sub <- m$gene_provenance$per_sample
      rows[[length(rows) + 1L]] <- sub
      if (is.data.frame(m$gene_provenance$symbol_conflicts) &&
        nrow(m$gene_provenance$symbol_conflicts) > 0L) {
        prior_conflicts[[length(prior_conflicts) + 1L]] <- m$gene_provenance$symbol_conflicts
      }
      next
    }
    ids <- as.character(rownames(m$X))
    ns <- .classify_feature_namespace(ids)
    sym_col <- .find_symbol_col(m$var)
    samp <- m$member_id %||% m$sample %||% m$accession %||% lbl
    if (length(samp) != 1L || is.na(samp) || !nzchar(samp)) samp <- lbl
    rows[[length(rows) + 1L]] <- data.frame(
      unit = lbl,
      sample = as.character(samp),
      original_namespace = ns,
      final_namespace = ns,
      source = if (ns %in% c("HGNC symbol", "MGI symbol")) "already_symbols" else "kept_ids",
      symbol_column = sym_col,
      species = NA_character_,
      release = NA_character_,
      assembly = NA_character_,
      annotation_source = NA_character_,
      n_features = as.integer(length(ids)),
      n_mapped = 0L,
      n_unmapped = as.integer(length(ids)),
      n_collisions = .count_duplicate_symbols(ids, m$var),
      stringsAsFactors = FALSE
    )
  }
  per_sample <- if (length(rows) > 0L) {
    df <- do.call(rbind, rows)
    rownames(df) <- NULL
    df
  } else {
    data.frame(
      unit = character(0), sample = character(0),
      original_namespace = character(0), final_namespace = character(0),
      source = character(0), symbol_column = character(0),
      species = character(0), release = character(0),
      assembly = character(0), annotation_source = character(0),
      n_features = integer(0), n_mapped = integer(0),
      n_unmapped = integer(0), n_collisions = integer(0),
      stringsAsFactors = FALSE
    )
  }
  conflicts <- .detect_symbol_conflicts(x, labels)
  if (length(prior_conflicts) > 0L) {
    conflicts <- do.call(rbind, c(prior_conflicts, list(conflicts)))
    conflicts <- conflicts[!duplicated(conflicts$gene_id), , drop = FALSE]
    rownames(conflicts) <- NULL
  }
  structure(
    list(
      per_sample = per_sample,
      features = NULL,
      symbol_conflicts = conflicts,
      annotation = list(
        species = NA_character_, release = NA_character_,
        assembly = NA_character_, source = NA_character_,
        supplied_mapping = FALSE
      )
    ),
    class = c("seqout_gene_provenance", "list")
  )
}

#' Complete the provenance after the rename, or when the IDs are kept
#' @noRd
.finalize_gene_provenance <- function(prov, original_ids, final_ids,
                                      resolved_names, status, source_label,
                                      annotation = NULL,
                                      symbol_col = NA_character_,
                                      failed = FALSE) {
  final_ns <- .classify_feature_namespace(final_ids)
  n_mapped <- as.integer(sum(status %in% c("mapped", "corrected")))
  n_unmapped <- as.integer(sum(status %in% c("unmapped", "unresolved", "ambiguous", "unchanged")))
  n_collisions <- as.integer(sum(final_ids != resolved_names))

  ps <- prov$per_sample
  if (is.data.frame(ps) && nrow(ps) > 0L) {
    ps$final_namespace <- rep(final_ns, nrow(ps))
    ps$source <- vapply(seq_len(nrow(ps)), function(i) {
      if (isTRUE(failed)) {
        return("failed")
      }
      if (identical(source_label, "file_column")) {
        own <- ps$symbol_column[i]
        if (!is.na(own) && nzchar(own)) {
          return(paste0("file_column:", own))
        }
        if (!is.na(symbol_col) && nzchar(symbol_col)) {
          return(paste0("file_column:", symbol_col, " (inherited)"))
        }
        return("file_column")
      }
      source_label
    }, character(1))
    if (!is.null(annotation)) {
      sp <- annotation$species %||% NA_character_
      rel <- annotation$release %||% NA_character_
      asm <- annotation$assembly %||% NA_character_
      src <- annotation$source %||% NA_character_
      ps$species <- rep(as.character(sp)[1], nrow(ps))
      ps$release <- rep(as.character(rel)[1], nrow(ps))
      ps$assembly <- rep(as.character(asm)[1], nrow(ps))
      ps$annotation_source <- rep(as.character(src)[1], nrow(ps))
    }
    ps$n_mapped <- rep(n_mapped, nrow(ps))
    ps$n_unmapped <- rep(n_unmapped, nrow(ps))
    ps$n_collisions <- rep(n_collisions, nrow(ps))
    prov$per_sample <- ps
  }

  prov$features <- data.frame(
    original = as.character(original_ids),
    input = as.character(original_ids),
    name = as.character(resolved_names),
    row_name = as.character(final_ids),
    status = as.character(status),
    stringsAsFactors = FALSE
  )
  prov$annotation <- annotation %||% list(
    species = NA_character_, release = NA_character_,
    assembly = NA_character_, source = source_label,
    supplied_mapping = FALSE
  )
  class(prov) <- c("seqout_gene_provenance", "list")
  prov
}

#' @export
print.seqout_gene_provenance <- function(x, ...) {
  ps <- x$per_sample
  n_s <- if (is.data.frame(ps)) nrow(ps) else 0L
  srcs <- if (n_s > 0L) paste(unique(ps$source), collapse = ", ") else "unknown"
  orig_ns <- if (n_s > 0L) paste(unique(ps$original_namespace), collapse = ", ") else "unknown"
  fin_ns <- if (n_s > 0L) paste(unique(ps$final_namespace), collapse = ", ") else "unknown"
  n_conf <- if (is.data.frame(x$symbol_conflicts)) nrow(x$symbol_conflicts) else 0L
  lines <- c(
    sprintf("<seqout_gene_provenance> (%d sample(s))", n_s),
    "i" = sprintf("Namespace: %s -> %s", orig_ns, fin_ns),
    "i" = sprintf("Source: %s", srcs)
  )
  if (n_conf > 0L) {
    lines <- c(lines, "!" = sprintf("Cross-sample symbol conflicts: %d feature(s)", n_conf))
  }
  cli::cli_inform(.cli_escape(lines))
  invisible(x)
}
