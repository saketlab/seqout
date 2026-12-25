#' Data model and grouping rules behind seqout_counts()
#'
#' A unit is the group of supplementary files that read as one matrix.
#' Grouping assembles 10x triplets and ranks filtered output first.
#' @noRd
NULL

#' @noRd
.series_key <- "\r__series__"

#' @noRd
.triplet_roles <- c("mtx", "barcodes", "features")

#' @noRd
.single_cell_roles <- c("mtx", "h5", "h5ad", "h5mu", "loom")

#' @noRd
.role_fmt <- c(
  h5 = "10x_h5", h5ad = "h5ad", h5mu = "h5mu", loom = "loom",
  rds = "rds", tar = "tar", rcc = "rcc", dcc = "dcc", table = "table"
)

#' @noRd
.fmt_rank <- c(
  "10x_mtx" = 0L, "10x_h5" = 1L, h5ad = 2L, h5mu = 2L,
  loom = 3L, rds = 4L, tar = 5L, rcc = 6L, dcc = 6L, table = 6L
)

#' Formats whose kind the format alone settles
#' @noRd
.fmt_kind <- c(
  "10x_mtx" = "single_cell", "10x_h5" = "single_cell",
  h5ad = "single_cell", h5mu = "single_cell", loom = "single_cell",
  rcc = "bulk", dcc = "bulk"
)

#' @noRd
.bulk_max_obs <- 32L
#' @noRd
.sc_min_obs <- 400L

#' Group supplementary files into readable units
#'
#' 10x triplets group by CellRanger directory or stripped role token.
#' Preferred units rank by assay, filtered state, then format.
#'
#' @param files A tibble of files with `url`, `role`, `sample`, `platform`,
#'   `member` and `name` columns.
#' @param accession The series or sample accession the files belong to.
#' @param assay Which assay to prefer when a sample carries several.
#'
#' @return A list of unit lists.
#' @noRd
.group_units <- function(files, accession, assay = "rna") {
  as_rows <- function(files) .mapply(function(...) list(...), as.list(files), NULL)
  # file_role() skips SpaceRanger assets: they make no unit, they join one
  spatial <- as_rows(files[files$role == "skip" & .is_spatial_asset(files$name), , drop = FALSE])
  files <- files[files$role != "skip", , drop = FALSE]
  n <- nrow(files)
  rows <- as_rows(files)
  key_samples <- files$sample
  key_samples[is.na(key_samples)] <- .series_key

  is_metadata <- files$role == "metadata"
  # kept as a unit too: the name cannot tell cell annotation from bulk counts
  is_loose <- any(files$role %in% .single_cell_roles) &
    files$role == "table" & .is_loose_annotation(files$name)
  metadata_idx <- which(is_metadata | is_loose)
  metadata <- lapply(
    split(metadata_idx, factor(key_samples[metadata_idx], levels = unique(key_samples[metadata_idx]))),
    function(idx) rows[idx]
  )

  named <- .named_triplets(files, key_samples)
  in_named <- seq_len(n) %in% unlist(named)
  is_triplet <- files$role %in% .triplet_roles
  triplet_idx <- which(is_triplet & !in_named)
  if (length(triplet_idx) > 0) {
    triplet_keys <- paste0(key_samples[triplet_idx], "\r", group_key(files$name[triplet_idx]))
    triplets <- lapply(
      split(triplet_idx, factor(triplet_keys, levels = unique(triplet_keys))),
      function(idx) rows[idx]
    )
  } else {
    triplets <- list()
  }

  for (key in names(named)) {
    triplets[[key]] <- Map(function(row, role) {
      row$role <- role
      row
    }, rows[named[[key]]], .triplet_roles)
  }

  unit_idx <- which(!is_metadata & !is_triplet & !in_named)
  units <- lapply(unit_idx, function(i) {
    f <- rows[[i]]
    list(
      label = if (!is.na(f$sample)) f$sample else f$name,
      fmt = unname(.role_fmt[[f$role]]),
      files = list(f),
      sample = f$sample,
      platform = f$platform
    )
  })

  leftovers <- list()
  triplet_units <- list()
  series_triplets <- sum(startsWith(names(triplets) %||% character(0), paste0(.series_key, "\r")))
  for (key in names(triplets)) {
    members <- triplets[[key]]
    roles <- vapply(members, function(m) m$role, character(1))
    sample <- members[[1]]$sample
    if (!all(.triplet_roles %in% roles)) {
      ks <- if (is.na(sample)) .series_key else sample
      leftovers[[ks]] <- c(leftovers[[ks]], members)
      next
    }
    triplet_units[[length(triplet_units) + 1]] <- list(
      # several series-level triplets (Set1, Set2) are told apart by their stem
      label = if (!is.na(sample)) sample else if (series_triplets > 1L) sub("^.*\r", "", key) else accession,
      fmt = "10x_mtx",
      files = members,
      sample = sample,
      platform = members[[1]]$platform
    )
  }

  units <- c(units, triplet_units, .pair_leftovers(leftovers, accession))
  units <- .attach_metadata(units, metadata)
  spatial_samples <- vapply(spatial, function(f) as.character(f$sample), character(1))
  units <- lapply(units, function(u) {
    # a sample's own assets, never the series' as annotation is shared
    own <- if (is.na(u$sample)) is.na(spatial_samples) else spatial_samples %in% u$sample
    u$spatial_files <- .spatial_for(u, spatial[own])
    u
  })
  .prefer_units(units, assay)
}

#' Keep the SpaceRanger files of a unit's own bin, lowres rather than hires
#'
#' The one place the two rules live: grouping and tar expansion both call it.
#' Mirrors `spatial_for()` in `python/src/seqout/counts_model.py`.
#' @noRd
.spatial_for <- function(unit, files) {
  names <- vapply(files, function(f) f$name, character(1))
  want <- .unit_bin_tag(unit)
  if (!is.na(want)) {
    bins <- .spatial_bin_tag(names)
    files <- files[is.na(bins) | bins == want]
    names <- names[is.na(bins) | bins == want]
  }
  canon <- .spatial_asset_name(names)
  if ("tissue_lowres_image.png" %in% canon) {
    files <- files[canon != "tissue_hires_image.png"]
  }
  files
}

#' Unit's Visium HD bin tag ("002um", "008um", "016um") or NA_character_
#' @noRd
.unit_bin_tag <- function(unit) {
  if (!is.list(unit) || length(unit$files) == 0L) {
    return(NA_character_)
  }
  joined <- paste(vapply(unit$files, function(f) f$name %||% "", character(1)), collapse = " ")
  .spatial_bin_tag(joined)
}

#' Where a unit's SpaceRanger assets are, apart from the files it is read from
#' @noRd
.unit_spatial_urls <- function(unit) {
  vapply(unit$spatial_files, function(f) f$url, character(1))
}

#' Triplets whose cell and gene files carry the submitter's names
#'
#' The matrix is a lone .mtx or a table: GSE178430 deposits MatrixMarket as
#' "_counts.txt" beside "_cellMeta.txt" and "_geneNames.txt". The cell file
#' takes the barcodes role here and still annotates the unit.
#'
#' @return Row indices (matrix, cells, genes) under each triplet's key.
#' @noRd
.named_triplets <- function(files, key_samples) {
  out <- list()
  keys <- paste0(key_samples, "\r", group_key(files$name))
  in_triplet <- files$role %in% .triplet_roles
  # not already one of a complete 10x triplet
  complete <- vapply(
    split(files$role[in_triplet], keys[in_triplet]),
    function(roles) all(.triplet_roles %in% roles), logical(1)
  )
  spare <- in_triplet & !(keys %in% names(complete)[complete])
  loose <- files$role %in% c("table", "metadata") | (spare & files$role != "mtx")
  # a real .mtx takes its files before a table of the same stem can
  for (i in c(which(spare & files$role == "mtx"), which(files$role == "table"))) {
    scope <- key_samples == key_samples[i]
    pair <- .named_triplet(files$name[i], files$name[scope & loose])
    if (!is.null(pair) && is.null(out[[keys[i]]])) {
      at <- match(pair, ifelse(scope, files$name, NA))
      out[[keys[i]]] <- c(i, at)
      # one matrix to a cell file and a gene file
      loose[at] <- FALSE
    }
  }
  out
}

#' Rescue a triplet whose files share no filename prefix
#'
#' One leftover file per 10x role forms a triplet. With several files of a role,
#' each matrix takes all of them as candidates.
#' @noRd
.pair_leftovers <- function(leftovers, accession) {
  out <- list()
  for (ks in names(leftovers)) {
    members <- leftovers[[ks]]
    roles <- vapply(members, function(m) m$role, character(1))
    role_index <- match(roles, .triplet_roles)
    counts <- tabulate(role_index, nbins = length(.triplet_roles))
    if (all(counts >= 1L) && length(members) > length(.triplet_roles)) {
      # names do not say which cell and gene file a matrix has. The read
      # step compares their lengths with the matrix
      candidates <- c(members[roles == "barcodes"], members[roles == "features"])
      for (m in members[roles == "mtx"]) {
        out[[length(out) + 1]] <- list(
          label = m$name, fmt = "10x_mtx", files = c(list(m), candidates),
          sample = m$sample, platform = m$platform
        )
      }
      next
    }
    if (!all(counts == 1L)) {
      next
    }
    ordered <- members[match(.triplet_roles, roles)]
    sample <- ordered[[1]]$sample
    out[[length(out) + 1]] <- list(
      label = if (!is.na(sample)) sample else accession,
      fmt = "10x_mtx",
      files = ordered,
      sample = sample,
      platform = ordered[[1]]$platform
    )
  }
  out
}

#' Give each unit the annotation files that describe it
#'
#' Sample metadata goes to that sample. Series metadata goes to every unit.
#' @noRd
.attach_metadata <- function(units, metadata) {
  shared <- metadata[[.series_key]]
  lapply(units, function(u) {
    own <- if (!is.na(u$sample)) metadata[[u$sample]] else NULL
    # a loose table is its own unit too. It does not annotate itself
    mine <- unlist(lapply(u$files, function(f) if (f$role == "table") f$url))
    u$metadata_files <- Filter(function(f) !(f$url %in% mine), c(own, shared))
    u
  })
}

#' Names that describe a unit: candidate name files describe other matrices too
#' @noRd
.own_names <- function(u) {
  names <- vapply(u$files, function(f) f$name, character(1))
  if (identical(u$fmt, "10x_mtx") && length(names) > length(.triplet_roles)) names[1] else names
}

#' Mark one unit per sample as preferred
#'
#' Filtered output ranks first, then structured formats. Other units stay selectable.
#' @noRd
.prefer_units <- function(units, assay) {
  if (length(units) == 0) {
    return(units)
  }
  keys <- vapply(units, function(u) if (is.na(u$sample)) "" else u$sample, character(1))
  has_per_sample <- any(nzchar(keys))
  groups <- split(seq_along(units), factor(keys, levels = unique(keys)))

  keyed <- nzchar(names(groups))
  for (g in which(keyed & lengths(groups) > 1)) {
    idx <- groups[[g]]
    units[idx] <- .label_distinctly(names(groups)[g], units[idx])
  }
  units <- .unique_labels(units)

  ranks <- .unit_ranks(units, assay)
  for (g in seq_along(groups)) {
    idx <- groups[[g]]
    best <- idx[which.min(ranks[idx])]
    preferred <- if (keyed[g]) {
      idx == best
    } else {
      # tied series-level files are libraries, or copies of per-sample ones
      !has_per_sample & abs(ranks[idx] - ranks[best]) < 1e-9
    }
    for (j in seq_along(idx)) {
      units[[idx[j]]]$preferred <- preferred[j]
    }
  }
  order_key <- order(!nzchar(keys), vapply(units, function(u) u$label, character(1)))
  units[order_key]
}

#' Give each of a sample's units a label that identifies it uniquely
#'
#' Duplicate labels select the first match, so append format or stem.
#' @noRd
.label_distinctly <- function(sample, members) {
  members <- lapply(members, function(u) {
    u$label <- paste0(sample, ":", u$fmt)
    u
  })
  labels <- vapply(members, function(u) u$label, character(1))
  if (length(unique(labels)) == length(members)) {
    return(members)
  }
  lapply(members, function(u) {
    stem <- sub("\\..*$", "", basename(u$files[[1]]$name))
    stem <- sub(paste0("^", sample), "", stem)
    stem <- gsub("^[._-]+|[._-]+$", "", stem)
    u$label <- paste0(sample, ":", if (nzchar(stem)) stem else u$fmt)
    u
  })
}

#' Rank every unit in one pass
#'
#' `filtered` is per file. Joined names can misread raw plus unfiltered units.
#' @noRd
.unit_ranks <- function(units, assay) {
  names_by_unit <- lapply(units, .own_names)
  joined_names <- vapply(names_by_unit, paste, character(1), collapse = " ")
  any_filtered <- vapply(names_by_unit, function(n) any(is_filtered(n)), logical(1))

  modality <- .modality_rank(joined_names, assay)
  fmts <- vapply(units, function(u) u$fmt, character(1))
  # <GSE>_RAW.tar repacks the per-sample files; another series-level file adds data
  img_tar <- fmts == "tar" & vapply(names_by_unit, function(n) {
    all(.is_image_archive(n) | grepl("GSE[0-9]+_RAW\\.tar$", n, ignore.case = TRUE))
  }, logical(1))
  fmt_score <- unname(.fmt_rank[fmts]) + ifelse(img_tar, 2, 0)
  # prefer raw, and prefer cellular-scale Visium HD bins ahead of 2 um grids
  normalised <- vapply(names_by_unit, function(n) any(.is_normalised(n)), logical(1))
  bin_rank <- .spatial_bin_rank(joined_names)
  # a table that a triplet is named around comes after a real .mtx
  by_name <- fmts == "10x_mtx" &
    !vapply(names_by_unit, function(n) grepl(".mtx", tolower(n[1]), fixed = TRUE), logical(1))
  modality * 100 + (!any_filtered) * 10 + fmt_score + normalised * 0.5 + bin_rank * 0.1 + by_name * 0.01
}

#' Whether per-cell annotation is available for a unit
#' @noRd
.unit_has_metadata <- function(u) {
  length(u$metadata_files) > 0 || u$fmt %in% .embedded_metadata_formats
}

#' Bulk or single-cell, decided on evidence
#'
#' Thresholds decide extremes. The middle stays unknown.
#'
#' @param obs_names Row labels of the observation table.
#' @param n_series_samples Samples in the series, an input to the decision.
#'
#' @return A list with `kind` and `evidence`.
#' @noRd
.infer_kind <- function(obs_names, n_series_samples = 0L) {
  n <- length(obs_names)
  head_names <- utils::head(as.character(obs_names), 200)
  ev <- character(0)

  if (length(head_names) > 0) {
    if (.mostly_barcodes(obs_names)) {
      return(list(kind = "single_cell", evidence = "row labels look like cell barcodes"))
    }
    if (n > .bulk_max_obs && .mostly(obs_names, "^[0-9]+x[0-9]+$")) {
      return(list(kind = "single_cell", evidence = "row labels look like spatial grid coordinates"))
    }
    if (.mostly(obs_names, "^GSM[0-9]+")) {
      return(list(kind = "bulk", evidence = "row labels are GSM accessions"))
    }
  }

  ev <- c(ev, sprintf("%d observations", n))
  if (n_series_samples > 0 && n <= n_series_samples) {
    ev <- c(ev, sprintf("no more observations than the %d samples in the series", n_series_samples))
    return(list(kind = "bulk", evidence = ev))
  }
  if (n <= .bulk_max_obs) {
    return(list(kind = "bulk", evidence = ev))
  }
  if (n >= .sc_min_obs) {
    return(list(kind = "single_cell", evidence = ev))
  }
  ev <- c(ev, sprintf(
    "between %d and %d, could be a Smart-seq plate", .bulk_max_obs, .sc_min_obs
  ))
  list(kind = "unknown", evidence = ev)
}

#' Keep every unit reachable by label
#'
#' .select_unit() matches on the label and takes the first hit, so a repeated
#' label hides every unit after the first.
#' @noRd
.unique_labels <- function(units) {
  labels <- vapply(units, function(u) u$label, character(1))
  if (!anyDuplicated(labels)) {
    return(units)
  }
  fixed <- make.unique(labels, sep = "_")
  for (i in seq_along(units)) units[[i]]$label <- fixed[[i]]
  units
}

.member_ext_pattern <- "\\.(rds|rdata|rda|h5ad|h5mu|h5|hdf5|loom|mtx|csv|tsv|txt|tab|rcc|dcc|tar|tgz|zip)$"

#' Trailing tokens that are not part of a sample ID
#' @noRd
.member_suffix_pattern <- paste0(
  "[._-]+(",
  "raw|filtered|unfiltered|norm|normalized|normalised|scaled|",
  "gex|rna|adt|hto|atac|totalseq|citeseq|scrna|scrnaseq|",
  "counts?|umi|matrix|mat|expr|expression|dge|data|processed|",
  "seurat|sce|obj|object|feature|features|bc|barcodes?|gene|genes|peak|peaks",
  ")$"
)

#' Path segments that never name a sample
#' @noRd
.generic_member_segs <- c(
  "filtered_feature_bc_matrix", "raw_feature_bc_matrix",
  "filtered_gene_bc_matrices", "raw_gene_bc_matrices",
  "filtered_peak_bc_matrix", "raw_peak_bc_matrix",
  "outs", "hg19", "hg38", "grch38", "mm10", "grcm38",
  "matrix", "barcodes", "features", "genes", "peaks"
)

#' Sample or member ID in a unit's label or filename
#'
#' `"HN1_gex_raw_counts.rds"` -> `"HN1"`,
#' `"HN40-3-05_gex_raw_counts.rds"` -> `"HN40-3-05"`,
#' `"S1/filtered_feature_bc_matrix"` -> `"S1"`.
#' @noRd
.member_sample_id <- function(unit) {
  if (!is.null(unit$member_id) && !is.na(unit$member_id) && nzchar(unit$member_id)) {
    return(as.character(unit$member_id))
  }
  # group_key() lowercases the label
  raw <- if (length(unit$files) > 0L) unit$files[[1]]$name else unit$label
  if (is.null(raw) || is.na(raw) || !nzchar(raw)) {
    return(NA_character_)
  }
  parts <- strsplit(as.character(raw), "/", fixed = TRUE)[[1]]
  parts <- parts[nzchar(parts) & parts != "."]
  if (length(parts) == 0L) {
    return(NA_character_)
  }
  # skip generic CellRanger directory names
  seg <- parts[length(parts)]
  for (i in rev(seq_along(parts))) {
    cand <- .strip_compression(tolower(parts[i]))
    cand_no_ext <- sub(.member_ext_pattern, "", cand)
    if (!cand_no_ext %in% .generic_member_segs) {
      seg <- parts[i]
      break
    }
  }
  stem <- .strip_compression(seg)
  stem <- sub(.member_ext_pattern, "", stem, ignore.case = TRUE)
  repeat {
    next_stem <- sub(.member_suffix_pattern, "", stem, ignore.case = TRUE)
    if (identical(next_stem, stem) || !nzchar(next_stem)) break
    stem <- next_stem
  }
  if (nzchar(stem)) stem else NA_character_
}
