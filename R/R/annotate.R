#' Label clusters by their strongest marker set
#'
#' Scores markers per cell, averages by cluster, and labels by the top set.
#' Marker sets with no genes in `x` are dropped with a warning.
#'
#' Scores are unscaled. Housekeeping-heavy sets can win.
#'
#' @param x A features by cells matrix, or a `seqout_matrix` from
#'   [seqout_matrix()] or [pool_counts()] (its `$X` is used).
#' @param clusters Cluster assignment per cell, one entry per column of `x`.
#' @param markers A named list of marker gene vectors, one per cell type.
#' @param normalize `TRUE` scales each cell to 10,000 counts and applies
#'   `log1p()`. `FALSE` uses `x` as given. `"auto"`, the default, scales when
#'   `x` holds whole numbers.
#'
#' @return A character vector of labels, named by cluster, with the cluster by
#'   marker-set score matrix attached as attribute `scores`.
#'
#' @examples
#' \dontrun{
#' markers <- list(
#'   neuron = c("Neurod2", "Tbr1"),
#'   microglia = c("Cx3cr1", "C1qa")
#' )
#' # obj is a clustered Seurat object (Seurat v5)
#' expr <- SeuratObject::LayerData(Seurat::JoinLayers(obj), layer = "data")
#' # Seurat v4: expr <- Seurat::GetAssayData(obj, assay = "RNA", slot = "data")
#'
#' labels <- QuickAnnotation(expr, obj$seurat_clusters, markers)
#' obj$celltype <- unname(labels[as.character(obj$seurat_clusters)])
#' }
#'
#' @export
quick_annotation <- function(x, clusters, markers, normalize = "auto") {
  if (inherits(x, "seqout_matrix")) {
    x <- x$X
  }
  if (length(clusters) != ncol(x)) {
    cli::cli_abort("{.arg clusters} has {length(clusters)} entr{?y/ies}, {.arg x} has {ncol(x)} cell{?s}.")
  }
  if (!is.list(markers) || is.null(names(markers))) {
    cli::cli_abort("{.arg markers} must be a named list of gene vectors.")
  }
  markers <- lapply(markers, intersect, rownames(x))
  empty <- lengths(markers) == 0
  if (any(empty)) {
    cli::cli_warn("No genes found for {.val {names(markers)[empty]}}; dropping.")
    markers <- markers[!empty]
  }
  if (length(markers) == 0) {
    cli::cli_abort("None of the marker genes are in {.arg x}.")
  }

  # library size uses every gene. Scoring uses marker rows
  normalize <- isTRUE(normalize) || (identical(normalize, "auto") && .looks_like_counts(x))
  total <- if (normalize) .col_sums(x)
  x <- x[unique(unlist(markers, use.names = FALSE)), , drop = FALSE]
  if (normalize) x <- .lognorm(x, total)

  scores <- vapply(markers, function(genes) {
    .col_means(x[genes, , drop = FALSE])
  }, numeric(ncol(x)))

  clusters <- droplevels(as.factor(clusters))
  by_cluster <- rowsum(scores, clusters) / as.vector(table(clusters))

  labels <- colnames(by_cluster)[max.col(by_cluster, ties.method = "first")]
  names(labels) <- rownames(by_cluster)
  attr(labels, "scores") <- by_cluster
  labels
}

#' Counts per 10,000, logged, given per-cell totals over all genes
#' @noRd
.lognorm <- function(x, total) {
  total[total == 0] <- 1
  if (methods::is(x, "Matrix")) {
    log1p(x %*% Matrix::Diagonal(x = 1e4 / total))
  } else {
    log1p(t(t(x) * (1e4 / total)))
  }
}

#' @noRd
.col_sums <- function(x) if (methods::is(x, "Matrix")) Matrix::colSums(x) else colSums(x)

#' @noRd
.col_means <- function(x) if (methods::is(x, "Matrix")) Matrix::colMeans(x) else colMeans(x)

#' Whole numbers mark raw counts. Check a sample.
#' @noRd
.looks_like_counts <- function(x) {
  values <- if (methods::is(x, "Matrix")) methods::slot(x, "x") else x
  if (length(values) > 1e4) values <- values[seq(1, length(values), length.out = 1e4)]
  all(values >= 0) && all(values == trunc(values))
}

#' Agreement of labels between neighbouring cells
#'
#' For each label, gives the share of neighbours that have the same label as
#' their cell. With `batch`, only the neighbours from a different batch count.
#' This shows whether labels agree across studies after an integration. A pair
#' with a missing label is not counted.
#'
#' @param neighbors An integer matrix with one row for each cell. A row holds
#'   the row numbers of the nearest neighbours of the cell, without the cell
#'   itself.
#' @param labels A vector with one label for each cell, or a data frame with
#'   one column for each set of labels.
#' @param batch A vector with the batch of each cell, for example the study.
#'
#' @return A named numeric vector: one share for each set of labels. With
#'   `batch`, the first element `other_batch` is the share of neighbours that
#'   come from a different batch.
#'
#' @export
#' @examples
#' # four cells in a line, each with its one nearest neighbour
#' neighbors <- matrix(c(2L, 1L, 4L, 3L))
#' NeighborAgreement(neighbors, c("T", "T", "B", "NK"))
#' NeighborAgreement(neighbors, c("T", "T", "B", "NK"), batch = c("a", "b", "a", "a"))
neighbor_agreement <- function(neighbors, labels, batch = NULL) {
  labels <- if (is.data.frame(labels)) as.list(labels) else list(labels = labels)
  n <- nrow(neighbors)
  # a short vector recycles silently
  sizes <- c(lengths(labels), batch = if (!is.null(batch)) length(batch))
  bad <- sizes[sizes != n]
  if (length(bad) > 0L) {
    cli::cli_abort(c(
      "{.arg labels} and {.arg batch} need one value for each row of {.arg neighbors}.",
      i = "{.arg neighbors} has {n} row{?s}; {.val {names(bad)}} {?has/have} {bad}."
    ))
  }
  # range() is one pass with no copy
  span <- if (length(neighbors) > 0L) range(neighbors) else c(1L, n)
  if (anyNA(span) || span[1] < 1L || span[2] > n) {
    cli::cli_abort("{.arg neighbors} must hold row numbers between 1 and {n}.")
  }
  other <- if (is.null(batch)) TRUE else matrix(batch[neighbors], n) != batch
  shares <- vapply(labels, function(v) {
    # integer codes compare faster than labels
    v <- as.integer(factor(v))
    neighbour <- matrix(v[neighbors], n)
    counted <- other & !is.na(neighbour) & !is.na(v)
    sum((neighbour == v) & counted) / sum(counted)
  }, numeric(1))
  if (is.null(batch)) shares else c(other_batch = mean(other), shares)
}
