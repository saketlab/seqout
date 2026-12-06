#' Format readers for counts matrices
#'
#' Readers return observations by features, which `.finish_unit()` transposes
#' to features by observations. A reader whose file is stored features by
#' observations returns it so, with `genes_by_cells = TRUE`, and is not turned
#' twice.
#' @noRd
NULL

#' Abort unless `pkg` is installed and name where to install it from
#' @noRd
.need <- function(pkg, what = "Reading this format",
                  repo = c("cran", "bioc")) {
  if (requireNamespace(pkg, quietly = TRUE)) {
    return(invisible(TRUE))
  }
  install <- switch(match.arg(repo),
    cran = 'install.packages("{pkg}")',
    bioc = 'BiocManager::install("{pkg}")'
  )
  cli::cli_abort(c(
    "{what} needs the {.pkg {pkg}} package.",
    i = paste0("Install it with {.code ", install, "}.")
  ))
}

#' @noRd
.is_compressed_file <- function(path) {
  if (grepl("\\.(gz|bgz|bz2|xz)$", path, ignore.case = TRUE)) {
    return(TRUE)
  }
  file.exists(path) && !is.null(.compression_kind(path))
}

#' Whether a shell pipeline of tools can read path: gzip reads gzip and bgzip only
#' @noRd
.gzip_tools <- function(path, tools) {
  .Platform$OS.type == "unix" && all(nzchar(Sys.which(tools))) &&
    identical(.compression_kind(path), "gz")
}

#' The compression a file's first bytes declare: "gz", "bz2", "xz" or NULL
#' @noRd
.compression_kind <- function(path) {
  con <- file(path, "rb")
  on.exit(close(con), add = TRUE)
  magic <- readBin(con, "raw", 6L)
  if (length(magic) >= 2L && identical(magic[1:2], as.raw(c(0x1f, 0x8b)))) {
    return("gz")
  }
  if (length(magic) >= 3L && identical(magic[1:3], charToRaw("BZh"))) {
    return("bz2")
  }
  if (length(magic) >= 6L && identical(magic[1:6], as.raw(c(0xfd, 0x37, 0x7a, 0x58, 0x5a, 0x00)))) {
    return("xz")
  }
  NULL
}

#' @noRd
.open_maybe_gz <- function(path, mode = "rt") {
  # gzfile() auto-detects gzip, bzip2, xz and plain streams on read
  if (grepl("^r", mode) && .is_compressed_file(path)) gzfile(path, mode) else file(path, mode)
}

#' @noRd
.read_split_lines <- function(path) {
  con <- .open_maybe_gz(path)
  on.exit(close(con), add = TRUE)
  lines <- readLines(con, warn = FALSE)
  lines <- lines[nzchar(lines)]
  if (length(lines) == 0) {
    return(list())
  }
  # the first of these the file uses. A table R wrote has spaces and quotes
  sep <- c(Filter(function(s) grepl(s, lines[1], fixed = TRUE), c("\t", ",", ";", " ")), "\t")[1]
  split <- strsplit(lines, sep, fixed = TRUE)
  if (any(grepl('"', lines, fixed = TRUE))) {
    split <- lapply(split, function(x) gsub('^"|"$', "", x))
  }
  split
}

#' @noRd
.column_of <- function(split, column = 1L) {
  if (length(split) == 0) {
    return(character(0))
  }
  widths <- lengths(split)
  if (all(widths >= column)) {
    starts <- cumsum(c(0L, widths[-length(widths)]))
    return(unlist(split, use.names = FALSE)[starts + column])
  }
  vapply(split, function(p) if (length(p) >= column) p[column] else p[1], character(1))
}

#' @noRd
.read_lines_col <- function(path, column = 1L) {
  .column_of(.read_split_lines(path), column)
}

#' @noRd
.is_label_header <- function(x) {
  tolower(x) %in% c("x", "barcode", "barcodes", "cell", "cells", "gene", "genes", "feature", "features")
}

#' @noRd
.drop_label_headers <- function(x) {
  x[!.is_label_header(x)]
}

#' Whether a file is MatrixMarket, whatever its name says
#' @noRd
.is_matrix_market <- function(path) {
  con <- .open_maybe_gz(path)
  on.exit(close(con), add = TRUE)
  startsWith(c(readLines(con, n = 1L, warn = FALSE), "")[1], "%%MatrixMarket")
}

#' Choose the barcode and feature files that have the lengths of a matrix
#' @noRd
.pick_by_length <- function(mtx, barcodes, features) {
  con <- .open_maybe_gz(mtx)
  on.exit(close(con), add = TRUE)
  repeat {
    line <- readLines(con, n = 1L, warn = FALSE)
    if (!length(line) || !startsWith(line, "%")) break
  }
  shape <- as.numeric(strsplit(line, "[[:space:]]+")[[1]][1:2])
  n_lines <- function(paths) {
    vapply(paths, function(p) {
      con <- .open_maybe_gz(p)
      on.exit(close(con), add = TRUE)
      as.numeric(length(readLines(con, warn = FALSE)))
    }, numeric(1))
  }
  cell_lines <- n_lines(barcodes)
  gene_lines <- n_lines(features)
  # the matrix and its transpose, each with or without a header row
  for (dims in list(shape, rev(shape))) {
    cells <- barcodes[cell_lines %in% (dims[2] + 0:1)]
    genes <- features[gene_lines %in% (dims[1] + 0:1)]
    if (length(cells) == 1L && length(genes) >= 1L) {
      return(list(barcodes = cells[[1]], features = genes[[1]]))
    }
  }
  cli::cli_abort(
    "{.file {basename(mtx)}}: no one barcode file and feature file has the lengths of the {shape[1]}x{shape[2]} matrix."
  )
}

#' Whether feature rows are BED intervals: chrom, start, end
#' @noRd
.is_bed <- function(rows) {
  head_rows <- utils::head(rows, 5L)
  length(head_rows) > 0L && all(vapply(head_rows, function(r) {
    length(r) >= 3L && all(grepl("^[0-9]+$", r[2:3]))
  }, logical(1)))
}

#' Read a 10x MatrixMarket triplet
#' @noRd
.read_10x_mtx <- function(mtx_path, barcodes_path, features_path, feature_type = NULL) {
  .need("Matrix")
  con <- .open_maybe_gz(mtx_path)
  on.exit(close(con), add = TRUE)
  m <- methods::as(Matrix::readMM(con), "CsparseMatrix")

  barcodes <- .drop_label_headers(.read_lines_col(barcodes_path, 1L))
  feature_rows <- .read_split_lines(features_path)
  # the rows go with their ids, or the type column slips by one
  feature_rows <- feature_rows[!.is_label_header(.column_of(feature_rows, 1L))]
  features <- .column_of(feature_rows, 1L)
  # an unknown header ("cellBarcode") is one label too many. Drop it where that fits
  for (drop in list(c(0L, 0L), c(0L, 1L), c(1L, 0L), c(1L, 1L))) {
    lens <- c(length(features), length(barcodes)) - drop
    if (all(dim(m) == lens) || all(dim(m) == rev(lens))) {
      if (drop[2]) barcodes <- barcodes[-1]
      if (drop[1]) {
        features <- features[-1]
        feature_rows <- feature_rows[-1]
      }
      break
    }
  }
  if (.is_bed(feature_rows)) {
    # a peak is named as 10x names it in an h5
    features <- vapply(feature_rows, function(r) paste0(r[1], ":", r[2], "-", r[3]), character(1))
    feature_rows <- as.list(features)
  }
  types <- .optional_column(feature_rows, 3L)
  keep <- .keep_feature_type(features, types, feature_type)

  by_gene <- nrow(m) == length(features) && ncol(m) == length(barcodes)
  if (by_gene) {
    m <- m[keep, , drop = FALSE]
    features <- features[keep]
  } else if (nrow(m) == length(barcodes) && ncol(m) == length(features)) {
    m <- m[, keep, drop = FALSE]
    features <- features[keep]
  } else {
    cli::cli_abort(
      "Matrix is {nrow(m)}x{ncol(m)} but there are {length(barcodes)} barcodes and {length(features)} features."
    )
  }

  var <- data.frame(row.names = make.unique(features))
  # a multiome ships genes and peaks in one matrix. The type tells them apart
  var <- .add_feature_column(var, .optional_column(feature_rows, 2L)[keep], "symbol")
  var <- .add_feature_column(var, types[keep], "feature_type")

  list(
    X = methods::as(m, "CsparseMatrix"),
    obs = data.frame(row.names = make.unique(barcodes)),
    var = var,
    genes_by_cells = by_gene
  )
}

#' Attach a feature column when the file carried one
#'
#' `values` must be subset to the retained features.
#' @noRd
.add_feature_column <- function(var, values, name) {
  if (length(values) != nrow(var) || all(is.na(values))) {
    return(var)
  }
  var[[name]] <- values
  var
}

#' @noRd
.keep_feature_type <- function(features, types, feature_type) {
  if (is.null(feature_type) || length(types) != length(features)) {
    return(rep(TRUE, length(features)))
  }
  keep <- types == feature_type
  if (!any(keep)) rep(TRUE, length(features)) else keep
}

#' Put rhdf5filters' plugins (LZF, Blosc, Zstd, ...) on HDF5's plugin path
#'
#' HDF5 caches the path at its first failed lookup, so this must run before
#' any read.
#' @noRd
.h5_plugins <- function() {
  if (!.has_rhdf5filters()) {
    return(invisible(FALSE))
  }
  dir <- rhdf5filters::hdf5_plugin_path()
  cur <- Sys.getenv("HDF5_PLUGIN_PATH")
  if (!dir %in% strsplit(cur, .Platform$path.sep, fixed = TRUE)[[1]]) {
    Sys.setenv(HDF5_PLUGIN_PATH = paste(c(dir, if (nzchar(cur)) cur), collapse = .Platform$path.sep))
  }
  invisible(TRUE)
}

#' @noRd
.has_rhdf5filters <- function() requireNamespace("rhdf5filters", quietly = TRUE)

#' Evaluate an HDF5 read and turn a missing compression filter into one clear error
#' @noRd
.with_h5_filters <- function(path, label, code) {
  .h5_plugins()
  tryCatch(code, error = function(e) {
    hit <- regmatches(
      conditionMessage(e),
      regexec("required filter '([^']+)' is not registered", conditionMessage(e))
    )[[1]]
    if (length(hit) < 2) stop(e)
    filter <- hit[2]
    cli::cli_abort(c(
      "{label}: {.file {basename(path)}} is compressed with the HDF5 filter {.val {filter}}, which this HDF5 cannot decode.",
      i = if (identical(tolower(filter), "lzf")) {
        "LZF is h5py's own filter; seqout's Python client reads this file as is."
      },
      i = if (.has_rhdf5filters()) {
        "Restart R so HDF5 rereads {.envvar HDF5_PLUGIN_PATH}, or point it at a plugin for {.val {filter}}."
      } else {
        "Install the plugins with {.code BiocManager::install(\"rhdf5filters\")}, then restart R."
      },
      i = "Or convert the file once in Python: {.code anndata.read_h5ad(p).write_h5ad(q, compression=\"gzip\")}."
    ), call = NULL)
  })
}

#' Decompress a gzipped file to a sibling without the .gz suffix
#'
#' HDF5 seeks, so it cannot read through gzip. GEO gzips .h5ad uploads anyway.
#' The sibling is reused on the next read.
#' @noRd
.gunzip_beside <- function(path) {
  kind <- .compression_kind(path)
  if (is.null(kind)) {
    return(path)
  }
  plain <- .strip_compression(path)
  if (identical(plain, path)) plain <- paste0(path, ".plain")
  if (!file.exists(plain)) {
    # write to scratch and rename. An interrupted copy must not look complete
    tmp <- tempfile("gunzip", tmpdir = dirname(path))
    on.exit(unlink(tmp), add = TRUE)
    # gzfile() decodes gzip, bzip2, and xz transparently on read
    src <- gzfile(path, "rb")
    dst <- file(tmp, "wb")
    on.exit(try(close(src), silent = TRUE), add = TRUE)
    on.exit(try(close(dst), silent = TRUE), add = TRUE)
    while (length(chunk <- readBin(src, "raw", 64L * 1024L^2)) > 0) writeBin(chunk, dst)
    close(dst)
    # zlib reads a cut-off stream without complaint. The gzip trailer has the length
    if (identical(kind, "gz") && file.size(tmp) %% 2^32 != .gzip_isize(path)) {
      cli::cli_abort(c(
        "{.file {basename(path)}} did not decompress to the size its gzip trailer records.",
        i = "The download is probably truncated. Delete {.path {path}} and retry."
      ))
    }
    if (!file.rename(tmp, plain)) {
      cli::cli_abort("Could not write {.path {plain}}.")
    }
  }
  plain
}

#' Uncompressed size, modulo 4 GiB, from the last four bytes of a gzip file
#' @noRd
.gzip_isize <- function(path) {
  con <- file(path, "rb")
  on.exit(close(con), add = TRUE)
  seek(con, file.size(path) - 4)
  sum(as.numeric(readBin(con, "raw", 4L)) * 256^(0:3))
}

#' Read a CellRanger HDF5 matrix
#' @noRd
.read_10x_h5 <- function(path, feature_type = NULL, label = basename(path)) {
  .need("hdf5r")
  .need("Matrix")
  .with_h5_filters(path, label, .read_10x_h5_file(path, feature_type))
}

#' @noRd
.read_10x_h5_file <- function(path, feature_type) {
  h5 <- hdf5r::H5File$new(.gunzip_beside(path), mode = "r")
  on.exit(h5$close_all(), add = TRUE)

  grp <- if ("matrix" %in% names(h5)) {
    h5[["matrix"]]
  } else {
    genomes <- Filter(function(n) inherits(h5[[n]], "H5Group"), names(h5))
    if (length(genomes) == 0) {
      cli::cli_abort("{basename(path)}: no matrix group found.")
    }
    h5[[genomes[1]]]
  }

  shape <- if ("shape" %in% names(grp)) grp[["shape"]]$read() else NULL
  barcodes <- as.character(grp[["barcodes"]]$read())
  if ("features" %in% names(grp)) {
    fgrp <- grp[["features"]]
    fnames <- names(fgrp)
    ids <- if ("id" %in% fnames) as.character(fgrp[["id"]]$read()) else NULL
    symbols <- if ("name" %in% fnames) as.character(fgrp[["name"]]$read()) else NULL
    types <- if ("feature_type" %in% fnames) as.character(fgrp[["feature_type"]]$read()) else character(0)
  } else {
    gnames <- names(grp)
    ids <- if ("genes" %in% gnames) as.character(grp[["genes"]]$read()) else NULL
    symbols <- if ("gene_names" %in% gnames) as.character(grp[["gene_names"]]$read()) else NULL
    types <- character(0)
  }
  features <- ids %||% symbols
  if (is.null(features)) {
    cli::cli_abort("{basename(path)}: no feature names found.")
  }

  n_genes <- if (!is.null(shape)) shape[1] else length(features)
  n_cells <- if (!is.null(shape)) shape[2] else length(barcodes)
  keep <- .keep_feature_type(features, types, feature_type)
  # cut before the branch below reassigns features
  kept_symbols <- if (!is.null(symbols) && length(symbols) == length(keep)) symbols[keep] else character(0)
  kept_types <- if (length(types) == length(keep)) types[keep] else character(0)

  data <- grp[["data"]]$read()
  indices <- grp[["indices"]]$read()
  indptr <- grp[["indptr"]]$read()

  if (!all(keep)) {
    feature_index <- which(keep)
    remap <- integer(length(features))
    remap[feature_index] <- seq_along(feature_index)
    data_index <- indices + 1L
    hit <- keep[data_index]
    cell_index <- rep.int(seq_len(n_cells), diff(indptr))
    m <- Matrix::sparseMatrix(
      i = remap[data_index[hit]], j = cell_index[hit], x = as.numeric(data[hit]),
      dims = c(length(feature_index), n_cells), index1 = TRUE
    )
    features <- features[keep]
  } else {
    # the file is CSC by cell, which is the orientation a unit ends in
    m <- Matrix::sparseMatrix(
      i = indices + 1L, p = indptr, x = as.numeric(data),
      dims = c(n_genes, n_cells), index1 = TRUE, repr = "C"
    )
  }

  var <- data.frame(row.names = make.unique(features))
  if (!is.null(ids)) {
    var <- .add_feature_column(var, kept_symbols, "symbol")
  }
  var <- .add_feature_column(var, kept_types, "feature_type")
  list(
    X = m,
    obs = data.frame(row.names = make.unique(barcodes)),
    var = var,
    genes_by_cells = TRUE
  )
}

#' Read an .h5ad written by anndata
#' @noRd
.read_h5ad <- function(path, label = basename(path)) {
  .need("hdf5r")
  .need("Matrix")
  out <- .with_h5_filters(path, label, .read_h5ad_file(path))
  if (.bare_index(rownames(out$obs)) && .bare_index(rownames(out$var))) {
    cli::cli_warn(c(
      "{label}: obs and var are indexed by row number only, so there are no gene names or barcodes.",
      i = "Orientation cannot be checked; obs is read as cells."
    ))
  }
  out
}

#' Probe the leading entries of an HDF5 matrix node for non-negative integer counts
#' @noRd
.h5ad_is_integer_counts <- function(node) {
  v <- tryCatch(
    {
      if (inherits(node, "H5Group")) {
        if (!("data" %in% names(node))) {
          return(FALSE)
        }
        d <- node[["data"]]$dims
        if (length(d) == 0L || d[1] == 0L) {
          return(TRUE)
        }
        as.numeric(node[["data"]][seq_len(min(256L, as.integer(d[1])))])
      } else {
        dims <- node$dims
        if (length(dims) < 2L || any(dims == 0L)) {
          return(TRUE)
        }
        s1 <- min(16L, as.integer(dims[1]))
        s2 <- min(16L, as.integer(dims[2]))
        as.numeric(node[seq_len(s1), seq_len(s2), drop = FALSE])
      }
    },
    error = function(e) NULL
  )
  !is.null(v) && length(v) > 0L && !anyNA(v) && all(v >= 0 & v == floor(v))
}

#' @noRd
.read_h5ad_group <- function(grp) {
  uns <- if ("uns" %in% names(grp)) grp[["uns"]]
  obs <- .read_h5ad_frame(grp[["obs"]], uns)
  var_grp <- grp[["var"]]
  x_node <- grp[["X"]]
  if (!.h5ad_is_integer_counts(x_node)) {
    picked <- FALSE
    if ("layers" %in% names(grp) && inherits(grp[["layers"]], "H5Group")) {
      layers <- grp[["layers"]]
      for (lnm in intersect(c("counts", "raw_counts"), names(layers))) {
        if (.h5ad_is_integer_counts(layers[[lnm]])) {
          x_node <- layers[[lnm]]
          picked <- TRUE
          break
        }
      }
    }
    if (!picked && "raw" %in% names(grp) && inherits(grp[["raw"]], "H5Group")) {
      raw_grp <- grp[["raw"]]
      if (all(c("X", "var") %in% names(raw_grp)) && .h5ad_is_integer_counts(raw_grp[["X"]])) {
        x_node <- raw_grp[["X"]]
        var_grp <- raw_grp[["var"]]
      }
    }
  }
  var <- .read_h5ad_frame(var_grp, uns)
  x <- .read_h5ad_x(x_node, nrow(obs), nrow(var))
  obs <- .attach_h5ad_spatial(grp, obs)
  list(X = x$X, obs = obs, var = var, genes_by_cells = x$genes_by_cells)
}

#' Extract /obsm/spatial (x, y) onto obs when present in an .h5ad/.h5mu group
#' @noRd
.attach_h5ad_spatial <- function(grp, obs) {
  if (!("obsm" %in% names(grp)) || !inherits(grp[["obsm"]], "H5Group")) {
    return(obs)
  }
  obsm <- grp[["obsm"]]
  if (!("spatial" %in% names(obsm))) {
    return(obs)
  }
  sp <- tryCatch(
    {
      node <- obsm[["spatial"]]
      if (inherits(node, "H5Group")) {
        df <- .read_h5ad_frame(node)
        as.matrix(df[, seq_len(min(2L, ncol(df))), drop = FALSE])
      } else {
        node$read(drop = FALSE)
      }
    },
    error = function(e) NULL
  )
  if (is.null(sp) || length(dim(sp)) != 2L) {
    return(obs)
  }
  if (nrow(sp) != nrow(obs) && ncol(sp) == nrow(obs)) {
    sp <- t(sp)
  }
  if (nrow(sp) == nrow(obs) && ncol(sp) >= 2L &&
    !all(c("spatial_x", "spatial_y") %in% names(obs))) {
    obs[["spatial_x"]] <- suppressWarnings(as.numeric(sp[, 1]))
    obs[["spatial_y"]] <- suppressWarnings(as.numeric(sp[, 2]))
  }
  obs
}

#' @noRd
.read_h5ad_file <- function(path) {
  h5 <- hdf5r::H5File$new(.gunzip_beside(path), mode = "r")
  on.exit(h5$close_all(), add = TRUE)
  .read_h5ad_group(h5)
}

.h5mu_aliases <- c(
  prot = "adt", protein = "adt", proteins = "adt", citeseq = "adt",
  gex = "rna", gene_expression = "rna",
  peaks = "atac", chromatin = "atac",
  hashtag = "hto", multiplexing = "hto"
)

#' @noRd
.h5mu_modality <- function(name) {
  low <- tolower(trimws(name))
  hit <- unname(.h5mu_aliases[low])
  if (!is.na(hit)) {
    return(hit)
  }
  found <- .modality_in_vec(low)
  if (!is.na(found)) found else low
}

#' Merge MuData global /obs columns onto one modality's obs
#' @noRd
.merge_h5mu_global_obs <- function(obs, global_obs, mod_key) {
  if (!is.data.frame(global_obs) || ncol(global_obs) == 0L) {
    return(obs)
  }
  extra <- global_obs
  pref <- paste0(mod_key, ":")
  has_pref <- startsWith(names(extra), pref)
  names(extra)[has_pref] <- substring(names(extra)[has_pref], nchar(pref) + 1L)
  add <- setdiff(names(extra), names(obs))
  if (length(add) > 0L) {
    idx <- match(rownames(obs), rownames(extra))
    for (nm in add) obs[[nm]] <- extra[[nm]][idx]
  }
  obs
}

#' Ordered modality group names inside an open .h5mu file
#' @noRd
.h5mu_keys <- function(h5, path) {
  if (!("mod" %in% names(h5)) || !inherits(h5[["mod"]], "H5Group")) {
    cli::cli_abort("{basename(path)}: no {.code /mod} group in {.file .h5mu}.")
  }
  mod_grp <- h5[["mod"]]
  keys <- Filter(function(n) inherits(mod_grp[[n]], "H5Group"), names(mod_grp))
  if ("mod-order" %in% hdf5r::h5attr_names(mod_grp)) {
    ord <- as.character(hdf5r::h5attr(mod_grp, "mod-order"))
    keys <- c(intersect(ord, keys), setdiff(keys, ord))
  }
  if (length(keys) == 0L) {
    cli::cli_abort("{basename(path)}: {.code /mod} holds no modalities.")
  }
  keys
}

#' Read every modality of a MuData .h5mu into a named list of (X, obs, var)
#' @noRd
.read_h5mu_modalities <- function(path, label = basename(path)) {
  .need("hdf5r")
  .need("Matrix")
  .with_h5_filters(path, label, {
    h5 <- hdf5r::H5File$new(.gunzip_beside(path), mode = "r")
    on.exit(h5$close_all(), add = TRUE)
    keys <- .h5mu_keys(h5, path)
    mod_grp <- h5[["mod"]]
    uns <- if ("uns" %in% names(h5)) h5[["uns"]]
    global_obs <- if ("obs" %in% names(h5)) {
      tryCatch(.read_h5ad_frame(h5[["obs"]], uns), error = function(e) NULL)
    }
    out <- list()
    for (k in keys) {
      parsed <- .read_h5ad_group(mod_grp[[k]])
      parsed$obs <- .merge_h5mu_global_obs(parsed$obs, global_obs, k)
      canon <- .h5mu_modality(k)
      out[[if (canon %in% names(out)) k else canon]] <- parsed
    }
    out
  })
}

#' Read only the preferred modality of a MuData .h5mu
#' @noRd
.read_h5mu <- function(path, assay = "rna", label = basename(path)) {
  .need("hdf5r")
  .need("Matrix")
  .with_h5_filters(path, label, {
    h5 <- hdf5r::H5File$new(.gunzip_beside(path), mode = "r")
    on.exit(h5$close_all(), add = TRUE)
    keys <- .h5mu_keys(h5, path)
    canon <- character(length(keys))
    for (i in seq_along(keys)) {
      c_i <- .h5mu_modality(keys[i])
      canon[i] <- if (c_i %in% canon[seq_len(i - 1L)]) keys[i] else c_i
    }
    chosen_canon <- .pick_assay(canon, assay)
    chosen_key <- keys[match(chosen_canon, canon)]
    uns <- if ("uns" %in% names(h5)) h5[["uns"]]
    global_obs <- if ("obs" %in% names(h5)) {
      tryCatch(.read_h5ad_frame(h5[["obs"]], uns), error = function(e) NULL)
    }
    parsed <- .read_h5ad_group(h5[["mod"]][[chosen_key]])
    parsed$obs <- .merge_h5mu_global_obs(parsed$obs, global_obs, chosen_key)
    parsed
  })
}

.loom_cell_keys <- c(
  "cellid", "cell_id", "obs_names", "cell_names", "barcode", "barcodes", "cell", "cells"
)
.loom_gene_keys <- c(
  "gene", "genes", "gene_names", "var_names", "gene_id", "symbol", "accession", "name"
)

#' @noRd
.loom_attrs <- function(grp, n, id_keys, prefix) {
  cols <- list()
  if (!is.null(grp) && inherits(grp, "H5Group")) {
    for (nm in names(grp)) {
      val <- tryCatch(grp[[nm]]$read(), error = function(e) NULL)
      if (is.data.frame(val) && nrow(val) == n) {
        for (fn in names(val)) {
          if (is.atomic(val[[fn]]) && length(val[[fn]]) == n) {
            cols[[paste0(nm, "_", fn)]] <- as.vector(val[[fn]])
          }
        }
      } else if (is.atomic(val) && length(val) == n && length(dim(val)) <= 1L) {
        # one byte per row: rawToChar() would fold the column into one string
        cols[[nm]] <- if (is.raw(val)) as.integer(val) else as.vector(val)
      }
    }
  }
  low_names <- tolower(trimws(names(cols)))
  hit <- match(id_keys, low_names, nomatch = 0L)
  hit <- hit[hit > 0L]
  id_idx <- if (length(hit) > 0L) {
    hit[1]
  } else {
    chars <- which(vapply(cols, is.character, logical(1)))
    if (length(chars) > 0L) chars[1] else 0L
  }
  ids <- if (id_idx > 0L) {
    out_ids <- as.character(cols[[id_idx]])
    cols[[id_idx]] <- NULL
    out_ids
  } else {
    paste0(prefix, seq_len(n))
  }
  if (length(cols) == 0L) {
    return(data.frame(row.names = make.unique(ids)))
  }
  df <- as.data.frame(cols, stringsAsFactors = FALSE, optional = TRUE)
  rownames(df) <- make.unique(ids)
  df
}

.h5_chunk_cols <- 2048L
# a slab is its rows or columns by the whole other side, so long sides take fewer
.h5_slab_elements <- 64e6
.sparse_auto_elements <- 2.5e5

#' Stream a 2D HDF5 dataset into a sparse CsparseMatrix (n_obs x n_var) in slabs
#' @noRd
.read_h5_dense_as_sparse <- function(ds, transpose_slabs = FALSE) {
  dims <- ds$dims
  if (length(dims) < 2L) {
    val <- ds$read(drop = FALSE)
    m <- methods::as(Matrix::Matrix(as.matrix(val), sparse = TRUE), "CsparseMatrix")
    return(if (transpose_slabs) Matrix::t(m) else m)
  }
  d1 <- as.integer(dims[1])
  d2 <- as.integer(dims[2])
  if (d1 == 0L || d2 == 0L) {
    nr <- if (transpose_slabs) d2 else d1
    nc <- if (transpose_slabs) d1 else d2
    return(Matrix::sparseMatrix(i = integer(0), j = integer(0), x = numeric(0), dims = c(nr, nc), repr = "C"))
  }
  if (!transpose_slabs) {
    step <- as.integer(max(1, min(.h5_chunk_cols, .h5_slab_elements %/% d1)))
    starts <- seq.int(1L, d2, by = step)
    blocks <- lapply(starts, function(j1) {
      j2 <- min(j1 + step - 1L, d2)
      slab <- ds[, j1:j2, drop = FALSE]
      methods::as(Matrix::Matrix(slab, sparse = TRUE), "CsparseMatrix")
    })
    return(if (length(blocks) == 1L) blocks[[1]] else do.call(cbind, blocks))
  }
  step <- as.integer(max(1, min(.h5_chunk_cols, .h5_slab_elements %/% d2)))
  starts <- seq.int(1L, d1, by = step)
  blocks <- lapply(starts, function(i1) {
    i2 <- min(i1 + step - 1L, d1)
    slab <- ds[i1:i2, , drop = FALSE]
    Matrix::t(methods::as(Matrix::Matrix(slab, sparse = TRUE), "CsparseMatrix"))
  })
  if (length(blocks) == 1L) blocks[[1]] else do.call(cbind, blocks)
}

#' Read a .loom HDF5 file in sparse slabs and never materialise the dense /matrix
#' @noRd
.read_loom <- function(path, label = basename(path)) {
  .need("hdf5r")
  .need("Matrix")
  .with_h5_filters(path, label, {
    h5 <- hdf5r::H5File$new(.gunzip_beside(path), mode = "r")
    on.exit(if (h5$is_valid) h5$close_all(), add = TRUE)
    if (!("matrix" %in% names(h5))) {
      if ("X" %in% names(h5)) {
        h5$close_all()
        return(.read_h5ad_file(path))
      }
      cli::cli_abort("{basename(path)}: no {.code /matrix} dataset in {.file .loom}.")
    }
    ds <- h5[["matrix"]]
    dims <- ds$dims
    # hdf5r reverses HDF5 dims: (n_genes, n_cells) on disk is c(n_cells, n_genes) here
    d1 <- if (length(dims) >= 1L) as.integer(dims[1]) else 0L
    d2 <- if (length(dims) >= 2L) as.integer(dims[2]) else 0L
    col_grp <- if ("col_attrs" %in% names(h5)) h5[["col_attrs"]]
    row_grp <- if ("row_attrs" %in% names(h5)) h5[["row_attrs"]]
    n_cells_attr <- if (!is.null(col_grp) && length(names(col_grp)) > 0L) {
      d <- col_grp[[names(col_grp)[1]]]$dims
      if (length(d) >= 1L) as.integer(d[1]) else NA_integer_
    } else {
      NA_integer_
    }
    needs_transpose <- !is.na(n_cells_attr) && d2 == n_cells_attr && d1 != n_cells_attr
    m <- .read_h5_dense_as_sparse(ds, transpose_slabs = needs_transpose)
    obs <- .loom_attrs(col_grp, nrow(m), .loom_cell_keys, "cell")
    var <- .loom_attrs(row_grp, ncol(m), .loom_gene_keys, "gene")
    list(X = m, obs = obs, var = var)
  })
}

#' @noRd
.bare_index <- function(x) {
  n <- length(x)
  # endpoints first: named indexes fail here before n strings are allocated
  n > 0 && is.character(x) && identical(x[[1]], "0") &&
    identical(x[[n]], as.character(n - 1L)) &&
    identical(x, as.character(seq_len(n) - 1L))
}

#' Read /X in whichever orientation costs no transpose
#'
#' @return `X` and `genes_by_cells`, which says whether `X` is already
#'   features by observations.
#' @noRd
.read_h5ad_x <- function(node, n_obs, n_var) {
  if (inherits(node, "H5Group")) {
    enc <- .h5_attr(node, "encoding-type")
    data <- node[["data"]]$read()
    indices <- node[["indices"]]$read()
    indptr <- node[["indptr"]]$read()
    if (identical(enc, "csc_matrix")) {
      return(list(X = Matrix::sparseMatrix(
        i = indices + 1L, p = indptr, x = as.numeric(data),
        dims = c(n_obs, n_var), index1 = TRUE, repr = "C"
      ), genes_by_cells = FALSE))
    }
    # CSR (n_obs, n_var) has the exact buffers of CSC (n_var, n_obs)
    return(list(X = Matrix::sparseMatrix(
      i = indices + 1L, p = indptr, x = as.numeric(data),
      dims = c(n_var, n_obs), index1 = TRUE, repr = "C"
    ), genes_by_cells = TRUE))
  }
  dims <- node$dims
  d1 <- if (length(dims) >= 1L) as.numeric(dims[1]) else 0
  d2 <- if (length(dims) >= 2L) as.numeric(dims[2]) else 0
  n_elem <- d1 * d2
  # a mostly-zero dense /X is read in slabs, never allocated whole
  if (length(dims) == 2L && n_elem >= .sparse_auto_elements) {
    s1 <- min(as.integer(d1), 256L)
    s2 <- min(as.integer(d2), 256L)
    probe <- node[seq_len(s1), seq_len(s2), drop = FALSE]
    if (n_elem > .Machine$integer.max || sum(probe == 0, na.rm = TRUE) >= 0.5 * length(probe)) {
      by_gene <- (as.integer(d1) == n_var && as.integer(d2) == n_obs)
      # slabs are turned as they are read, so the whole matrix never is
      return(list(
        X = .read_h5_dense_as_sparse(node, transpose_slabs = !by_gene),
        genes_by_cells = TRUE
      ))
    }
  }
  dense <- node$read(drop = FALSE)
  list(X = dense, genes_by_cells = nrow(dense) == n_var && ncol(dense) == n_obs)
}

#' @noRd
.h5_attr <- function(node, name) {
  if (!(name %in% hdf5r::h5attr_names(node))) {
    return(NA_character_)
  }
  as.character(hdf5r::h5attr(node, name))[1]
}

#' @noRd
.decode_h5_codes <- function(codes, cats) {
  codes <- as.integer(codes)
  idx <- ifelse(!is.na(codes) & codes >= 0L, codes + 1L, NA_integer_)
  cats[idx]
}

#' @noRd
.read_h5ad_frame <- function(grp, uns = NULL) {
  if (!inherits(grp, "H5Group")) {
    return(.read_h5ad_legacy_frame(grp, uns))
  }
  index_key <- .h5_attr(grp, "_index")
  if (is.na(index_key)) index_key <- "_index"
  idx <- if (index_key %in% names(grp)) as.character(.read_h5ad_array(grp[[index_key]])) else character(0)
  cats_grp <- if ("__categories" %in% names(grp) && inherits(grp[["__categories"]], "H5Group")) {
    grp[["__categories"]]
  }

  cols <- setdiff(names(grp), c(index_key, "__categories"))
  out <- list()
  for (nm in cols) {
    val <- tryCatch(.read_h5ad_column(grp, nm, cats_grp = cats_grp, uns = uns), error = function(e) NULL)
    if (!is.null(val) && length(val) == length(idx)) out[[nm]] <- val
  }
  if (length(out) == 0) {
    return(data.frame(row.names = make.unique(idx)))
  }
  df <- as.data.frame(out, stringsAsFactors = FALSE, optional = TRUE)
  rownames(df) <- make.unique(idx)
  df
}

#' Read obs or var as anndata before 0.7 wrote it
#'
#' One compound dataset holds the table. A categorical is integer codes there,
#' with its levels under `uns/<column>_categories`.
#' @noRd
.read_h5ad_legacy_frame <- function(node, uns = NULL) {
  df <- as.data.frame(node$read(), stringsAsFactors = FALSE, optional = TRUE)
  index_key <- intersect(c("index", "_index", "obs_names", "var_names"), names(df))
  idx <- if (length(index_key) > 0) {
    as.character(df[[index_key[1]]])
  } else {
    as.character(seq_len(nrow(df)) - 1L)
  }
  df[index_key] <- NULL
  for (nm in names(df)) {
    key <- paste0(nm, "_categories")
    if (!is.null(uns) && key %in% names(uns)) {
      levels <- as.character(uns[[key]]$read())
      df[[nm]] <- .decode_h5_codes(df[[nm]], levels)
    }
  }
  rownames(df) <- make.unique(idx)
  df
}

#' @noRd
.read_h5ad_column <- function(grp, nm, cats_grp = NULL, uns = NULL) {
  node <- grp[[nm]]
  if (inherits(node, "H5Group")) {
    if (all(c("codes", "categories") %in% names(node))) {
      codes <- node[["codes"]]$read()
      cats <- as.character(node[["categories"]]$read())
      return(.decode_h5_codes(codes, cats))
    }
  }
  v <- .read_h5ad_array(node)
  if (is.null(v) || (is.array(v) && length(dim(v)) > 1)) {
    return(NULL)
  }
  if ((is.integer(v) || is.numeric(v)) && !is.logical(v)) {
    if (!is.null(cats_grp) && nm %in% names(cats_grp)) {
      cats <- as.character(.read_h5ad_array(cats_grp[[nm]]))
      return(.decode_h5_codes(v, cats))
    }
    key <- paste0(nm, "_categories")
    if (!is.null(uns) && key %in% names(uns)) {
      cats <- as.character(.read_h5ad_array(uns[[key]]))
      return(.decode_h5_codes(v, cats))
    }
  }
  v
}

#' A dataset, or an anndata nullable array (values + mask), as newer anndata writes indexes
#' @noRd
.read_h5ad_array <- function(node) {
  if (!inherits(node, "H5Group")) {
    return(node$read())
  }
  if (!all(c("values", "mask") %in% names(node))) {
    return(NULL)
  }
  v <- node[["values"]]$read()
  v[as.logical(node[["mask"]]$read())] <- NA
  v
}

#' Read counts out of an .rds
#'
#' Handles matrices, data frames, Seurat objects, and SingleCellExperiment objects.
#' @noRd
.read_rds <- function(path, assay = "rna") {
  obj <- .read_rds_object(path)
  side_frames <- attr(obj, ".seqout_workspace_frames", exact = TRUE)
  out <- .counts_from_object(obj, assay)
  if (ncol(out$obs) == 0L && is.list(side_frames) && length(side_frames) > 0L) {
    hit <- Filter(function(df) nrow(df) == nrow(out$X), side_frames)
    if (length(hit) > 0L) {
      meta <- hit[[1]]
      obs_ids <- rownames(out$X)
      if (!is.null(obs_ids) && all(obs_ids %in% rownames(meta))) {
        meta <- meta[obs_ids, , drop = FALSE]
      } else {
        rownames(meta) <- obs_ids
      }
      out$obs <- meta
    }
  }
  out
}

#' Read an .rds through however many gzip layers it carries
#'
#' `saveRDS()` gzips by default. `gzcon()` over `gzfile()` handles an added
#' gzip layer and also reads plain `.rds` files.
#' @noRd
.read_rds_object <- function(path, frame = FALSE) {
  con <- gzcon(gzfile(path, "rb"))
  on.exit(close(con), add = TRUE)
  tryCatch(readRDS(con), error = function(e) .read_rdata_object(path, e, frame))
}

#' Read the object out of a `save()` workspace
#'
#' Submitters name a workspace .RData, .rda or even .rds. `readRDS()` reads
#' none of them. The largest matrix-like object is returned.
#' `frame = TRUE` asks for the annotation saved beside it instead.
#' @noRd
.read_rdata_object <- function(path, cause, frame = FALSE) {
  env <- new.env(parent = emptyenv())
  # two gzip layers, as for readRDS(): save() compresses and GEO does again
  con <- gzcon(gzfile(path, "rb"))
  on.exit(close(con), add = TRUE)
  loaded <- tryCatch(load(con, envir = env), error = function(e) character(0))
  objs <- Filter(
    function(x) {
      isS4(x) || is.matrix(x) || is.data.frame(x) ||
        inherits(x, c("DGEList", "EList"))
    },
    mget(loaded, envir = env)
  )
  if (length(objs) == 0) {
    stop(cause)
  }
  tables <- Filter(is.data.frame, objs)
  if (frame && length(tables) > 0) objs <- tables
  non_tables <- Filter(function(x) !is.data.frame(x), objs)
  pool <- if (!frame && length(non_tables) > 0) non_tables else objs
  picked <- pool[[which.max(vapply(pool, utils::object.size, numeric(1)))]]
  if (!frame && !is.data.frame(picked) && length(tables) > 0) {
    attr(picked, ".seqout_workspace_frames") <- unname(tables)
  }
  picked
}

#' @noRd
.counts_from_object <- function(obj, assay = "rna") {
  if (inherits(obj, "DGEList") || (is.list(obj) && !is.data.frame(obj) && is.matrix(obj$counts))) {
    out <- .orient_counts(obj$counts, obj$samples, container = TRUE)
    if (is.data.frame(obj$genes) && nrow(obj$genes) == nrow(out$var)) {
      genes <- obj$genes
      rownames(genes) <- rownames(out$var)
      out$var <- genes
    }
    return(out)
  }
  if (inherits(obj, "EList") || (is.list(obj) && !is.data.frame(obj) && is.matrix(obj$E))) {
    out <- .orient_counts(obj$E, obj$targets, container = TRUE)
    if (is.data.frame(obj$genes) && nrow(obj$genes) == nrow(out$var)) {
      genes <- obj$genes
      rownames(genes) <- rownames(out$var)
      out$var <- genes
    }
    return(out)
  }
  if (inherits(obj, c("dgCMatrix", "dgTMatrix", "dgRMatrix", "lgCMatrix", "ngCMatrix", "dgeMatrix", "matrix", "Matrix"))) {
    return(.orient_counts(obj, NULL, container = FALSE))
  }
  if (is.data.frame(obj)) {
    is_num <- vapply(obj, is.numeric, logical(1))
    if (!is_num[1] && ncol(obj) >= 2L && identical(rownames(obj), as.character(seq_len(nrow(obj))))) {
      ids <- make.unique(as.character(obj[[1]]))
      obj <- obj[-1]
      rownames(obj) <- ids
      is_num <- vapply(obj, is.numeric, logical(1))
    }
    num_col_names <- names(obj)[is_num]
    cells_in_rows <- (.mostly_barcodes(rownames(obj)) ||
      .mostly_cell_rows(rownames(obj), num_col_names, "")) && !.mostly_barcodes(num_col_names)
    is_ann <- if (cells_in_rows) {
      !is_num
    } else {
      !is_num | .is_var_col(names(obj), is_num)
    }
    var_df <- obj[, is_ann, drop = FALSE]
    num_df <- obj[, !is_ann, drop = FALSE]
    rm(obj)
    m <- .df_to_csparse(num_df)
    rm(num_df)
    out <- .orient_counts(m, NULL, container = FALSE, cells_in_rows = cells_in_rows)
    if (ncol(var_df) > 0L) {
      if (nrow(var_df) == nrow(out$var)) out$var <- var_df else if (nrow(var_df) == nrow(out$obs)) out$obs <- var_df
    }
    return(out)
  }
  if (isS4(obj) && "colData" %in% methods::slotNames(obj)) {
    return(.counts_from_se(obj))
  }
  if (isS4(obj) && all(c("assayData", "phenoData") %in% methods::slotNames(obj))) {
    ad <- methods::slot(obj, "assayData")
    m <- ad[["counts"]] %||% ad[["exprs"]]
    if (!is.null(m)) {
      pdata <- tryCatch(methods::slot(methods::slot(obj, "phenoData"), "data"), error = function(e) NULL)
      fdata <- tryCatch(methods::slot(methods::slot(obj, "featureData"), "data"), error = function(e) NULL)
      out <- .orient_counts(m, pdata, container = TRUE)
      if (is.data.frame(fdata) && nrow(fdata) == nrow(out$var) && ncol(fdata) > 0L) {
        rownames(fdata) <- rownames(out$var)
        out$var <- fdata
      }
      return(out)
    }
  }
  if (isS4(obj) && "assays" %in% methods::slotNames(obj)) {
    assays <- methods::slot(obj, "assays")
    inner <- assays[[.pick_assay(names(assays), assay)]]
    out <- .orient_counts(.seurat_counts(inner), .s4_meta(obj), container = TRUE)
    imgs <- if ("images" %in% methods::slotNames(obj)) {
      tryCatch(methods::slot(obj, "images"), error = function(e) NULL)
    }
    if (is.list(imgs) && length(imgs) > 0L) {
      out$spatial_images <- imgs
      out$obs <- .attach_seurat_image_coords(out$obs, imgs)
    }
    return(out)
  }
  cli::cli_abort("Could not find a counts matrix in this object ({class(obj)[1]}).")
}

#' Extract tissue coordinates from Seurat @images onto obs
#' @noRd
.attach_seurat_image_coords <- function(obs, imgs) {
  if (!is.data.frame(obs) || nrow(obs) == 0L) {
    return(obs)
  }
  sx <- rep(NA_real_, nrow(obs))
  sy <- rep(NA_real_, nrow(obs))
  for (img in imgs) {
    tc <- tryCatch(
      {
        if (requireNamespace("SeuratObject", quietly = TRUE)) {
          SeuratObject::GetTissueCoordinates(img)
        } else {
          NULL
        }
      },
      error = function(e) NULL
    )
    if (is.data.frame(tc) && nrow(tc) > 0L) {
      cell_col <- match("cell", tolower(names(tc)), nomatch = 0L)
      ids <- if (cell_col > 0L) as.character(tc[[cell_col]]) else rownames(tc)
      num_cols <- which(vapply(tc, is.numeric, logical(1)))
      if (length(num_cols) >= 2L && length(ids) == nrow(tc)) {
        idx <- match(rownames(obs), ids)
        hit <- !is.na(idx) & is.na(sx)
        sx[hit] <- as.numeric(tc[[num_cols[1]]][idx[hit]])
        sy[hit] <- as.numeric(tc[[num_cols[2]]][idx[hit]])
      }
    }
  }
  if (any(!is.na(sx) & !is.na(sy)) && !all(c("spatial_x", "spatial_y") %in% names(obs))) {
    obs[["spatial_x"]] <- sx
    obs[["spatial_y"]] <- sy
  }
  obs
}

#' Counts of one Seurat assay, with its names
#'
#' Seurat v5 keeps one copy of the cell and feature names beside the layers,
#' so a layer taken out on its own has none. An assay split by sample holds
#' one counts layer for each (`counts.a`, `counts.b`), with the features that
#' sample kept. They are bound back into one matrix in the assay's cell order.
#' @noRd
.seurat_counts <- function(inner) {
  layers <- tryCatch(methods::slot(inner, "layers"), error = function(e) NULL)
  if (!is.list(layers) || length(layers) == 0L) {
    return(.s4_first(inner, c("counts", "data")))
  }
  nm <- names(layers)
  picks <- if ("counts" %in% nm) "counts" else nm[startsWith(nm, "counts.")]
  if (!length(picks)) picks <- nm[1]
  named <- function(slot, layer) {
    map <- methods::slot(inner, slot)
    rownames(map)[as.logical(map[, layer])]
  }
  mats <- lapply(picks, function(layer) {
    m <- layers[[layer]]
    if (is.null(rownames(m))) rownames(m) <- named("features", layer)
    if (is.null(colnames(m))) colnames(m) <- named("cells", layer)
    m
  })
  if (length(mats) == 1L) {
    return(mats[[1]])
  }
  genes <- rownames(methods::slot(inner, "features"))
  mats <- lapply(mats, function(m) {
    m <- methods::as(methods::as(m, "CsparseMatrix"), "dMatrix")
    Matrix::sparseMatrix(
      i = match(rownames(m), genes)[m@i + 1L], p = m@p, x = m@x,
      dims = c(length(genes), ncol(m)), dimnames = list(genes, colnames(m))
    )
  })
  m <- do.call(cbind, mats)
  m[, intersect(rownames(methods::slot(inner, "cells")), colnames(m)), drop = FALSE]
}

#' Counts, cells and features of a SummarizedExperiment
#'
#' `DropletUtils::read10xCounts()` leaves the columns unnamed and puts the
#' barcode in `colData`. Rows are then named by `rowData`'s id.
#' @noRd
.counts_from_se <- function(obj) {
  .need("SummarizedExperiment", "Reading a SummarizedExperiment", repo = "bioc")
  available <- SummarizedExperiment::assayNames(obj)
  m <- SummarizedExperiment::assay(obj, if ("counts" %in% available) "counts" else 1L)
  obs <- as.data.frame(SummarizedExperiment::colData(obj))
  var <- as.data.frame(SummarizedExperiment::rowData(obj))
  first_unique <- function(df, columns) {
    for (v in df[intersect(columns, names(df))]) {
      if (!anyDuplicated(v)) {
        return(as.character(v))
      }
    }
    NULL
  }
  dimnames(m) <- list(
    rownames(m) %||% first_unique(var, c("ID", "gene_id")) %||% paste0("gene", seq_len(nrow(m))),
    colnames(m) %||% first_unique(obs, c("Barcode", "barcode")) %||% paste0("cell", seq_len(ncol(m)))
  )
  out <- .orient_counts(m, obs)
  rownames(out$obs) <- rownames(out$X)
  # SpatialExperiment stores spot/cell coordinates in int_colData$spatialCoords
  if ("int_colData" %in% methods::slotNames(obj)) {
    sc <- tryCatch(methods::slot(obj, "int_colData")[["spatialCoords"]], error = function(e) NULL)
    if (!is.null(sc) && length(dim(sc)) == 2L && nrow(sc) == nrow(out$obs) && ncol(sc) >= 2L) {
      cnames <- colnames(sc)
      if (is.null(cnames) || length(cnames) < 2L || any(!nzchar(cnames[1:2]))) {
        cnames <- c("spatial_x", "spatial_y")
      }
      for (j in 1:2) {
        if (!(cnames[j] %in% names(out$obs))) {
          out$obs[[cnames[j]]] <- as.numeric(sc[, j])
        }
      }
    }
  }
  if ("Symbol" %in% names(var)) out$var$symbol <- as.character(var$Symbol)
  out
}

#' @noRd
.pick_assay <- function(available, assay) {
  if (length(available) == 0) {
    cli::cli_abort("The object carries no assays.")
  }
  .check_assay(assay)
  if (is.null(assay) || is.na(assay)) {
    return(available[1])
  }
  hit <- available[.modality_matches(available, assay)]
  if (length(hit) > 0) hit[1] else available[1]
}

#' @noRd
.modality_matches <- function(names_vec, assay) {
  found <- .modality_in_vec(names_vec)
  !is.na(found) & found == assay
}

#' @noRd
.s4_first <- function(obj, candidates) {
  for (nm in candidates) {
    val <- tryCatch(methods::slot(obj, nm), error = function(e) NULL)
    if (!is.null(val) && (inherits(val, "Matrix") || is.matrix(val))) {
      return(val)
    }
    if (is.list(val) && length(val) > 0) {
      return(val[[1]])
    }
  }
  cli::cli_abort("No counts slot found on a {class(obj)[1]} object.")
}

#' @noRd
.s4_meta <- function(obj) {
  for (nm in c("meta.data", "colData")) {
    val <- tryCatch(methods::slot(obj, nm), error = function(e) NULL)
    if (is.data.frame(val)) {
      return(val)
    }
    if (!is.null(val) && inherits(val, "DFrame")) {
      return(as.data.frame(val))
    }
  }
  NULL
}

#' Convert a numeric data.frame or large dense matrix to CsparseMatrix in column slabs
#' @noRd
.df_to_csparse <- function(df) {
  nr <- nrow(df)
  nc <- ncol(df)
  if (nr == 0L || nc == 0L) {
    return(Matrix::sparseMatrix(
      i = integer(0), j = integer(0), x = numeric(0),
      dims = c(nr, nc), dimnames = list(rownames(df), colnames(df)), repr = "C"
    ))
  }
  starts <- seq.int(1L, nc, by = 1024L)
  blocks <- lapply(starts, function(j1) {
    j2 <- min(j1 + 1023L, nc)
    slab <- as.matrix(df[, j1:j2, drop = FALSE])
    storage.mode(slab) <- "double"
    methods::as(Matrix::Matrix(slab, sparse = TRUE), "CsparseMatrix")
  })
  out <- if (length(blocks) == 1L) blocks[[1]] else do.call(cbind, blocks)
  dimnames(out) <- list(rownames(df), colnames(df))
  out
}

#' @noRd
.as_csparse_bounded <- function(m) {
  if (inherits(m, "CsparseMatrix") && inherits(m, "dMatrix")) {
    return(m)
  }
  if (inherits(m, c("lgCMatrix", "ngCMatrix", "lgeMatrix"))) {
    m <- methods::as(m, "dMatrix")
  }
  if (is.matrix(m) && as.numeric(nrow(m)) * as.numeric(ncol(m)) >= 1e7) {
    return(.df_to_csparse(m))
  }
  methods::as(m, "CsparseMatrix")
}

#' @noRd
.orient_counts <- function(m, meta, container = TRUE, cells_in_rows = NULL) {
  m <- .as_csparse_bounded(m)
  if (is.null(rownames(m))) rownames(m) <- paste0("gene", seq_len(nrow(m)))
  if (is.null(colnames(m))) colnames(m) <- paste0("cell", seq_len(ncol(m)))
  # bare matrices on GEO occasionally store cells in rows
  # a caller that already read the row labels (spatial grid, CosMx) decides
  cells_in_rows <- cells_in_rows %||%
    (!isTRUE(container) && .mostly_barcodes(rownames(m)) && !.mostly_barcodes(colnames(m)))
  if (!cells_in_rows) {
    m <- Matrix::t(m)
  }
  obs <- if (!is.null(meta) && nrow(meta) == nrow(m)) {
    meta
  } else {
    data.frame(row.names = rownames(m))
  }
  list(X = m, obs = obs, var = data.frame(row.names = colnames(m)))
}

#' Best delimiter for a block of lines, or NULL if none splits them cleanly
#'
#' Uniform widest split wins. Quotes protect commas inside sample names.
#' `sep = ""` is scan()'s whitespace mode.
#' @noRd
.best_sep <- function(lines, candidates = c("\t", ";", ",", "")) {
  score <- vapply(candidates, function(sep) {
    n <- utils::count.fields(textConnection(lines),
      sep = sep, quote = "\"",
      comment.char = ""
    )
    # NA means an unterminated quote, so the candidate failed
    if (!anyNA(n) && length(unique(n)) == 1L && n[1] >= 2L) n[1] else 0L
  }, integer(1), USE.NAMES = FALSE)
  if (any(score > 0L)) candidates[which.max(score)] else NULL
}

#' Detect a table's delimiter
#'
#' Data rows decide. The header is fallback when rows are ragged.
#'
#' @param lines The first few lines of the file, header included.
#'
#' @return One of `"\t"`, `";"`, `","` or `""` (whitespace).
#' @noRd
.sniff_sep <- function(lines) {
  .best_sep(lines[-1]) %||% .best_sep(lines[1]) %||% ","
}

# featureCounts and htseq tables put gene annotation in numeric columns beside
# the sample columns. Transposed blindly, each becomes an observation
.var_cols <- c(
  "length", "genelength", "gene_length", "exonlength", "effective_length",
  "efflength", "merged_length", "start", "end", "start_position",
  "end_position", "width", "gc", "gc_content",
  # vendor (Novogene, BGI) numeric annotation
  "gene_start", "gene_end", "gene_dbxref", "dbxref", "entrezid", "entrez_id", "entrez"
)

# bare words that are also sample names ("GC" is germinal centre)
.var_cols_leading <- c("gc", "start", "end")

#' Which numeric columns are gene annotation
#'
#' A bare name counts only in the leading block featureCounts writes, before
#' the first count column. The compound names hold anywhere, since vendor
#' tables put them last.
#' @noRd
.is_var_col <- function(nms, is_num) {
  low <- tolower(trimws(nms))
  hit <- is_num & low %in% .var_cols
  first_count <- which(is_num & !hit)[1]
  if (!is.na(first_count)) {
    hit[seq_along(hit) > first_count & low %in% .var_cols_leading] <- FALSE
  }
  hit
}

#' Which columns hold a length-normalised value beside raw counts
#'
#' Vendor tables mix FPKM.S1 and count.S1. Keep the counts, else each sample
#' appears twice.
#' @noRd
.normalised_cols <- function(x) {
  x <- tolower(x)
  tok <- function(w) grepl(paste0("(^|[._ -])(", w, ")([._ -]|$)"), x)
  norm <- tok("fpkm|rpkm|tpm|cpm")
  raw <- tok("count|counts|readcount|reads")
  if (any(norm) && any(raw & !norm)) norm else rep(FALSE, length(x))
}

# htseq-count appends its summary rows to the counts. STAR does the same in
# ReadsPerGene.out.tab. Drop summary rows to preserve library-size estimates.
.qc_rows <- c(
  "no_feature", "ambiguous", "too_low_aqual", "not_aligned",
  "alignment_not_unique", "n_unmapped", "n_multimapping", "n_nofeature",
  "n_ambiguous"
)

#' @noRd
.is_qc_row <- function(x) {
  startsWith(x, "__") | tolower(gsub("^_+|_+$", "", x)) %in% .qc_rows
}

#' Whether the first line contains counts
#'
#' An htseq-count gene/count row read as a header loses the first gene
#' and labels the sample with a count.
#' @noRd
.headerless <- function(line, sep) {
  fields <- if (identical(sep, "")) {
    strsplit(trimws(line), "[[:space:]]+")[[1]]
  } else {
    strsplit(line, sep, fixed = TRUE)[[1]]
  }
  # numeric sample ids make a header look like counts
  first <- tolower(gsub('^"|"$', "", fields[1]))
  length(fields) >= 2L && !anyNA(suppressWarnings(as.numeric(fields[-1]))) &&
    !first %in% .index_names
}

#' First-column names that only a header row carries
#' @noRd
.index_names <- c(
  "key", "id", "gene", "genes", "gene_id", "geneid", "gene_ids", "gene_name",
  "gene_symbol", "symbol", "ensembl", "ensembl_id", "ensembl_gene_id", "feature",
  "feature_id", "name", "transcript_id", "probe", "probe_id", "id_ref", ""
)

#' Name the unnamed count columns after the file they came from
#' @noRd
.headerless_names <- function(path, n) {
  stem <- sub("\\..*$", "", basename(path))
  if (n == 1L) stem else paste0(stem, "_", seq_len(n))
}

#' Read a delimited counts table
#'
#' Annotation columns, including featureCounts gene lengths and coordinates,
#' move to `var`. htseq and STAR summary rows are dropped.
#' @noRd
.read_table <- function(path) {
  con <- .open_maybe_gz(path)
  head_lines <- readLines(con, n = 60L, warn = FALSE)
  close(con)
  # BD Rhapsody and featureCounts open with "#" lines about the run
  hashed <- head_lines[cumprod(startsWith(head_lines, "#")) == 1]
  banner <- length(hashed)
  head_lines <- utils::head(head_lines[seq_along(head_lines) > banner], 4L)
  if (length(head_lines) > 0L && startsWith(head_lines[1], "%%MatrixMarket")) {
    cli::cli_abort(c(
      "{.path {basename(path)}} is a MatrixMarket file with no cell or gene names beside it.",
      i = "Read it with {.fn Matrix::readMM}."
    ))
  }
  # Agilent FE output: TYPE row, then FEPARAMS
  if (length(head_lines) >= 2L && startsWith(head_lines[1], "TYPE\t") &&
    startsWith(head_lines[2], "FEPARAMS\t")) {
    cli::cli_abort(c(
      "{.path {basename(path)}} is Agilent Feature Extraction microarray output, not a counts table.",
      i = "Its signal is in the {.field gProcessedSignal} column of the FEATURES block."
    ))
  }
  sep <- .sniff_sep(head_lines)
  # count.fields() keeps the empty field that a delimiter at the end leaves
  fields <- function(line) {
    n <- utils::count.fields(textConnection(line), sep = sep, quote = "\"", comment.char = "")
    if (length(n) == 1L && !is.na(n)) n else -1L
  }
  # "#gene<tab>S1<tab>S2" is the header, not a remark about the run
  if (banner > 0L && fields(hashed[banner]) > 1L && fields(hashed[banner]) == fields(head_lines[1])) {
    head_lines <- c(hashed[banner], head_lines)
    banner <- banner - 1L
  }
  headerless <- .headerless(head_lines[1], sep)

  # fread only takes regular rows. A header one field short is R's row names
  widths <- vapply(head_lines[-1], fields, integer(1), USE.NAMES = FALSE)
  width1 <- fields(head_lines[1])
  short <- !headerless && length(widths) > 0L && all(widths == width1 + 1L)
  regular <- length(widths) > 0L && width1 > 0L && (short || all(widths == width1))
  # read.delim()'s whitespace mode is one space per field in what R writes
  fread_sep <- if (nzchar(sep)) sep else if (!any(grepl("\t|  |^ | $", head_lines))) " " else ""
  df <- .read_delim(
    path, sep,
    header = !headerless, skip = banner, fast = regular, fread_sep = fread_sep,
    col_names = if (short) c("row.names", scan(text = head_lines[1], what = "", sep = sep, quote = "\"", quiet = TRUE))
  )
  # Explicit cell-ID headers (BD Rhapsody, Xenium, MERSCOPE) and CosMx (fov, cell_ID)
  first_col_low <- if (!headerless) tolower(trimws(names(df)[1])) else ""
  cosmx_obs <- NULL
  if (!headerless && ncol(df) >= 3L && identical(first_col_low, "fov") &&
    tolower(trimws(names(df)[2])) %in% c("cell_id", "cellid")) {
    fov_v <- df[[1]]
    cid_v <- df[[2]]
    ids <- paste0(fov_v, "_", cid_v)
    cosmx_obs <- data.frame(fov = fov_v, cell_ID = cid_v, stringsAsFactors = FALSE)
    df <- df[-c(1L, 2L)]
    cell_header <- TRUE
  } else if (!headerless && ncol(df) >= 4L &&
    identical(tolower(trimws(names(df)[2])), "fov") &&
    tolower(trimws(names(df)[3])) %in% c("cell_id", "cellid")) {
    raw_ids <- as.character(df[[1]])
    fov_v <- df[[2]]
    cid_v <- df[[3]]
    ids <- if (all(grepl("^[0-9]+$", utils::head(raw_ids, 50L)))) {
      paste0(fov_v, "_", cid_v)
    } else {
      raw_ids
    }
    cosmx_obs <- data.frame(fov = fov_v, cell_ID = cid_v, stringsAsFactors = FALSE)
    df <- df[-c(1L, 2L, 3L)]
    cell_header <- TRUE
  } else {
    cell_header <- !headerless && first_col_low %in% .id_col_names
    ids <- as.character(df[[1]])
    df <- df[-1]
  }
  n_dup <- sum(duplicated(ids))
  if (n_dup > 0L) {
    ids <- make.unique(ids)
    cli::cli_inform(
      "{.path {basename(path)}}: {n_dup} repeated feature name{?s} made unique ({.code make.unique()})."
    )
  }
  rownames(df) <- ids
  if (!is.null(cosmx_obs)) rownames(cosmx_obs) <- ids
  if (headerless) {
    names(df) <- .headerless_names(path, ncol(df))
  }

  qc <- .is_qc_row(rownames(df))
  if (any(qc)) {
    cli::cli_inform(
      "{.path {basename(path)}}: dropped {sum(qc)} summary row{?s}: {.val {rownames(df)[qc]}}."
    )
    df <- df[!qc, , drop = FALSE]
    if (!is.null(cosmx_obs)) cosmx_obs <- cosmx_obs[!qc, , drop = FALSE]
  }

  # trailing delimiters parse as all-NA columns
  empty <- vapply(df, function(v) all(is.na(v)), logical(1))
  df <- df[, !empty, drop = FALSE]
  is_num <- vapply(df, is.numeric, logical(1))
  num_col_names <- names(df)[is_num]
  # barcodes, spatial grid spots ("50x26"), CosMx IDs, or cell_by_gene tables have cells in rows
  cells_in_rows <- (
    cell_header ||
      .mostly_barcodes(rownames(df)) ||
      .mostly_cell_rows(rownames(df), num_col_names, basename(path))
  ) && !.mostly_barcodes(num_col_names)
  # "GC" is gene metadata when rows are genes, an HGNC symbol when rows are cells
  is_ann <- if (cells_in_rows) {
    !is_num
  } else {
    !is_num | .is_var_col(names(df), is_num) | .normalised_cols(names(df))
  }
  var <- df[, is_ann, drop = FALSE]
  df <- df[, !is_ann, drop = FALSE]
  if (cells_in_rows) {
    if (!is.null(cosmx_obs)) {
      for (cn in names(cosmx_obs)) {
        if (!(cn %in% names(var))) var[[cn]] <- cosmx_obs[[cn]]
      }
    }
    var <- .attach_grid_coords(var, rownames(df))
  }
  nr <- nrow(df)
  nc <- ncol(df)
  if (nr == 0L || nc == 0L) {
    cli::cli_abort(c(
      "{.path {basename(path)}}: read as an empty matrix.",
      i = "Split on {.val {sep}} into {nc} count column{?s}, {sum(is_ann)} annotation column{?s} and {nr} row{?s}."
    ))
  }
  n_elem <- as.numeric(nr) * as.numeric(nc)
  sc_shaped <- cells_in_rows || (.mostly_barcodes(names(df)) && nc >= 64L)
  use_sparse <- requireNamespace("Matrix", quietly = TRUE) && (
    n_elem > .Machine$integer.max ||
      ((n_elem >= .sparse_auto_elements || sc_shaped) && {
        probe_cols <- seq_len(min(nc, 32L))
        probe_rows <- seq_len(min(nr, 256L))
        probe <- as.matrix(df[probe_rows, probe_cols, drop = FALSE])
        sum(probe == 0, na.rm = TRUE) >= 0.5 * length(probe)
      })
  )
  if (use_sparse) {
    row_ids <- rownames(df)
    col_ids <- names(df)
    sp <- .df_to_csparse(df)
    rm(df)
    m <- if (cells_in_rows) sp else Matrix::t(sp)
    rm(sp)
    if (cells_in_rows) {
      return(list(X = m, obs = var, var = data.frame(row.names = col_ids)))
    }
    return(list(X = m, obs = data.frame(row.names = col_ids), var = var))
  }

  m <- if (cells_in_rows) as.matrix(df) else t(as.matrix(df))
  rm(df)

  if (cells_in_rows) {
    return(list(X = m, obs = var, var = data.frame(row.names = colnames(m))))
  }
  list(
    X = m,
    obs = data.frame(row.names = rownames(m)),
    var = var
  )
}

#' Read a delimited file into a data frame, first column kept as a column
#'
#' `read.delim()` infers every column's type in R, which is slow on a per-cell
#' table. `data.table::fread()` is used when it can read the file.
#' @noRd
.read_delim <- function(path, sep, header, skip = 0L, fast = TRUE, col_names = NULL, fread_sep = sep) {
  if (fast && nzchar(fread_sep) && requireNamespace("data.table", quietly = TRUE)) {
    named <- !is.null(col_names)
    df <- tryCatch(
      data.table::fread(
        .gunzip_beside(path),
        sep = fread_sep, header = header && !named, skip = skip + named, check.names = FALSE,
        quote = "\"", data.table = FALSE, integer64 = "double", showProgress = FALSE,
        colClasses = list(character = 1L),
        na.strings = "NA", dec = "."
      ),
      # what fread refuses or only reads with a warning goes the slow way
      error = function(e) NULL, warning = function(w) NULL
    )
    if (!is.null(df) && (!named || ncol(df) == length(col_names))) {
      if (named) names(df) <- col_names
      return(df)
    }
  }
  con <- .open_maybe_gz(path)
  on.exit(close(con), add = TRUE)
  # symbol-keyed tables repeat names for distinct loci
  utils::read.delim(
    con,
    sep = sep, row.names = NULL, check.names = FALSE, header = header, skip = skip
  )
}

#' Whether most labels are cell barcodes, as `.infer_kind()` reads them
#' @noRd
.mostly_barcodes <- function(labels) {
  .mostly(labels, "^[ACGTN]{12,}(-[0-9]+)?$")
}

#' Whether more than half of the first 200 labels match a pattern
#' @noRd
.mostly <- function(labels, pattern) {
  head_labels <- utils::head(as.character(labels), 200)
  sum(grepl(pattern, head_labels)) > length(head_labels) / 2
}

#' @noRd
.grid_label <- "^[0-9]+(\\.[0-9]+)?x[0-9]+(\\.[0-9]+)?$"

#' Whether row labels / filename indicate spatial or imaging single-cell rows
#' @noRd
.mostly_cell_rows <- function(row_labels, col_labels, file_name = "") {
  if (grepl("cell_by_gene|exprmat", tolower(file_name))) {
    return(TRUE)
  }
  if (length(row_labels) == 0L) {
    return(FALSE)
  }
  # DBiT-seq / legacy ST "<x>x<y>" spot grid labels ("50x26")
  if (.mostly(row_labels, .grid_label)) {
    return(TRUE)
  }
  # CosMx "c_<slide>_<fov>_<cell>" labels
  if (.mostly(row_labels, "^c_[0-9]+_[0-9]+_[0-9]+$")) {
    return(TRUE)
  }
  # Vizgen MERSCOPE 128-bit EntityIDs (>=15 digits) or UUIDs with non-numeric gene columns
  head_cols <- utils::head(as.character(col_labels), 50L)
  gene_like_cols <- length(head_cols) > 0L &&
    sum(grepl("^[A-Za-z]", head_cols)) > length(head_cols) / 2
  gene_like_cols && .mostly(row_labels, "^([0-9]{15,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-)")
}

#' Parse `<x>x<y>` spot grid labels (DBiT-seq / 1k ST) into numeric x, y columns
#' @noRd
.attach_grid_coords <- function(obs, ids) {
  if (!.mostly(ids, .grid_label)) {
    return(obs)
  }
  if (!all(c("x", "y") %in% tolower(names(obs)))) {
    parts <- strsplit(as.character(ids), "x", fixed = TRUE)
    obs[["x"]] <- suppressWarnings(vapply(parts, function(p) as.numeric(p[1]), numeric(1)))
    obs[["y"]] <- suppressWarnings(vapply(parts, function(p) if (length(p) >= 2L) as.numeric(p[2]) else NA_real_, numeric(1)))
  }
  obs
}

#' A column only when every row has it
#'
#' .column_of() falls back to the first column, which passes feature ids off
#' as feature classes on a two-column features.tsv.
#' @noRd
.optional_column <- function(split, column) {
  if (length(split) == 0 || !all(lengths(split) >= column)) {
    return(character(0))
  }
  .column_of(split, column)
}

#' Lines between `<tag>` and `</tag>` in a NanoString RCC or DCC file
#' @noRd
.tag_section <- function(lines, tag, drop_blank = FALSE) {
  from <- match(paste0("<", tag, ">"), lines)
  to <- match(paste0("</", tag, ">"), lines)
  if (is.na(from) || is.na(to) || to <= from + 1L) {
    return(character(0))
  }
  body <- lines[(from + 1L):(to - 1L)]
  if (drop_blank) body[nzchar(body)] else body
}

#' The `key,value` lines of a tagged section, as a prefixed named list
#'
#' @param dcc DCC sections carry blank lines and quoted values.
#' @noRd
.tag_attrs <- function(lines, tag, prefix, dcc = FALSE) {
  kv <- strsplit(.tag_section(lines, tag, drop_blank = dcc), ",", fixed = TRUE)
  kv <- kv[lengths(kv) >= 1L]
  vals <- vapply(kv, function(x) {
    if (length(x) <= 1L) {
      return(NA_character_)
    }
    value <- paste(x[-1], collapse = ",")
    if (dcc) gsub('^"|"$', "", value) else value
  }, "")
  stats::setNames(as.list(vals), paste0(prefix, vapply(kv, `[`, "", 1L)))
}

#' Read a NanoString nCounter RCC file
#'
#' One lane, one observation. CodeClass goes to var for housekeeping and spike-in normalisation.
#'
#' @param path An .RCC or .RCC.gz file.
#' @param label Observation name. A trailing .RCC or .RCC.gz is dropped.
#' @noRd
.read_rcc <- function(path, label = basename(path)) {
  con <- .open_maybe_gz(path)
  lines <- sub("\r$", "", readLines(con, warn = FALSE))
  close(con)
  code <- .tag_section(lines, "Code_Summary")
  if (length(code) < 2L || !startsWith(code[1], "CodeClass")) {
    cli::cli_abort("{.path {basename(path)}}: no {.code <Code_Summary>} table; not an nCounter RCC file.")
  }
  tab <- utils::read.csv(text = code, colClasses = "character", check.names = FALSE)
  names(tab) <- tolower(names(tab))
  counts <- suppressWarnings(as.numeric(tab$count))
  if (anyNA(counts)) {
    cli::cli_abort("{.path {basename(path)}}: {sum(is.na(counts))} non-numeric count{?s} in {.code <Code_Summary>}.")
  }
  # a probe name can recur across code classes
  id <- tab$name
  dup <- id %in% id[duplicated(id)]
  id[dup] <- paste(id[dup], tab$codeclass[dup], sep = "|")

  label <- sub("\\.rcc(\\.gz)?$", "", label, ignore.case = TRUE)
  obs <- data.frame(row.names = label)
  a <- c(
    .tag_attrs(lines, "Sample_Attributes", "sample_"),
    .tag_attrs(lines, "Lane_Attributes", "lane_")
  )
  obs[names(a)] <- a
  for (k in intersect(c("lane_FovCount", "lane_FovCounted", "lane_BindingDensity"), names(obs))) {
    obs[[k]] <- suppressWarnings(as.numeric(obs[[k]]))
  }

  list(
    X = matrix(counts, nrow = 1L, dimnames = list(label, id)),
    obs = obs,
    var = data.frame(code_class = tab$codeclass, accession = tab$accession, row.names = id)
  )
}

#' Read a NanoString GeoMx DSP Digital Count Conversion (.dcc) file
#'
#' One ROI/AOI per file. `<Code_Summary>` holds `RTS_ID,count` rows.
#' `<Scan_Attributes>` and `<NGS_Processing_Attributes>` go to `obs`.
#' @noRd
.read_dcc <- function(path, label = basename(path)) {
  con <- .open_maybe_gz(path)
  lines <- trimws(sub("\r$", "", readLines(con, warn = FALSE)))
  close(con)
  code <- .tag_section(lines, "Code_Summary", drop_blank = TRUE)
  if (length(code) < 1L) {
    cli::cli_abort("{.path {basename(path)}}: no {.code <Code_Summary>} table; not a GeoMx DCC file.")
  }
  has_header <- grepl("^(rts|target|probe|code)", tolower(code[1])) &&
    is.na(suppressWarnings(as.numeric(strsplit(code[1], ",", fixed = TRUE)[[1]][2])))
  tab <- utils::read.csv(
    text = code, header = has_header, colClasses = "character", check.names = FALSE
  )
  if (ncol(tab) < 2L) {
    cli::cli_abort("{.path {basename(path)}}: invalid {.code <Code_Summary>} in DCC file.")
  }
  id <- make.unique(as.character(tab[[1]]))
  counts <- suppressWarnings(as.numeric(tab[[2]]))
  if (anyNA(counts)) {
    cli::cli_abort("{.path {basename(path)}}: {sum(is.na(counts))} non-numeric count{?s} in {.code <Code_Summary>}.")
  }

  scan_a <- .tag_attrs(lines, "Scan_Attributes", "scan_", dcc = TRUE)
  ngs_a <- .tag_attrs(lines, "NGS_Processing_Attributes", "ngs_", dcc = TRUE)
  clean_label <- sub("\\.dcc(\\.gz|\\.bz2|\\.xz)?$", "", label, ignore.case = TRUE)
  obs_id <- if (!is.null(scan_a[["scan_ID"]]) && nzchar(scan_a[["scan_ID"]])) {
    scan_a[["scan_ID"]]
  } else {
    clean_label
  }
  obs <- data.frame(row.names = obs_id)
  all_a <- c(scan_a, ngs_a)
  obs[names(all_a)] <- all_a
  for (k in intersect(
    c("ngs_Raw", "ngs_Trimmed", "ngs_Stitched", "ngs_Aligned", "ngs_umiQ30", "ngs_rtsQ30"),
    names(obs)
  )) {
    obs[[k]] <- suppressWarnings(as.numeric(obs[[k]]))
  }

  list(
    X = matrix(counts, nrow = 1L, dimnames = list(obs_id, id)),
    obs = obs,
    var = data.frame(rts_id = as.character(tab[[1]]), row.names = id)
  )
}
