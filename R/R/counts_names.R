#' File-role classification for GEO supplementary files
#'
#' Mirrors the Python client role names.
#' @noRd
NULL

#' @noRd
.meta_name_hints <- c(
  # "metada": the whole word, and the "metada.tsv" some submitters write
  "metada", "metatable", "meta_data", "meta-data", "meta.data", "_meta.", ".meta.",
  "cell_meta", "cellmeta", "annotation", "annot", "celltype",
  "cell_type", "cell.type", "cell_label", "cell2patient",
  "phenotype", "pdata", "obs.csv", "obs.tsv",
  # BD Rhapsody's per-cell tables beside its MolsPerCell counts
  "vdj_percell", "sample_tag_calls",
  # Spatial per-spot / per-bead / per-cell coordinate tables (Slide-seq, Curio, Stereo-seq)
  "coords", "coordinates", "beadlocations", "bead_locations",
  "spatial_info", "spatial_locations"
)

#' Words that mean annotation only beside a single-cell matrix: on their own,
#' "GSE1_all_samples.txt" is as likely a bulk counts table.
#' @noRd
.loose_annotation <- paste0(
  "(^|[._-])(clusters?|clustering|info|samples?|cells?|cellinfo|labels?|idents?",
  "|coldata|obs|batch(es)?)$"
)

#' @noRd
.counts_name_hints <- c(
  "count", "matrix", "expr", "umi", "tpm", "fpkm", "cpm", "rpkm", "dge"
)

#' @noRd
.embedded_metadata_formats <- c("rds", "h5ad", "h5mu", "loom")

#' Whether a file name is an ATAC fragments file
#'
#' Submitters spell it fragments.tsv.gz, atac_fragments.tsv.gz,
#' filtered-fragments.tsv.gz and .atac.fragments.bed.gz.
#' @noRd
.is_fragments <- function(names) {
  low <- tolower(names)
  grepl("fragments", low, fixed = TRUE) &
    grepl("[.](tsv|bed|txt)([.](gz|bgz|bz2|xz))?$", low)
}

#' Canonical SpaceRanger filename for a spatial sidecar, or NA_character_
#' @noRd
.spatial_asset_name <- function(names) {
  stem <- .strip_compression(tolower(basename(names)))
  out <- rep(NA_character_, length(stem))
  out[grepl("tissue_positions_list[.](csv|tsv|txt)$", stem)] <- "tissue_positions_list.csv"
  out[is.na(out) & grepl("tissue_positions[.](csv|tsv|txt)$", stem)] <- "tissue_positions.csv"
  out[is.na(out) & grepl("tissue_positions[.]parquet$", stem)] <- "tissue_positions.parquet"
  out[grepl("scalefactors_json[.]json$", stem)] <- "scalefactors_json.json"
  out[grepl("tissue_lowres_image[.]png$", stem)] <- "tissue_lowres_image.png"
  out[grepl("tissue_hires_image[.]png$", stem)] <- "tissue_hires_image.png"
  out
}

#' @noRd
.is_spatial_asset <- function(names) {
  !is.na(.spatial_asset_name(names))
}

#' Whether a file name is a SpaceRanger tissue_positions table
#' @noRd
.is_spatial_positions <- function(names) {
  .spatial_asset_name(names) %in% c(
    "tissue_positions_list.csv", "tissue_positions.csv", "tissue_positions.parquet"
  )
}

#' Visium HD bin resolution tag ("002um", "008um", "016um") or NA_character_
#' @noRd
.spatial_bin_tag <- function(text) {
  low <- tolower(as.character(text))
  m <- regmatches(low, regexec("(?:^|[/_.-])(?:square_)?0*(2|8|16)um(?:[/_.-]|$)", low, perl = TRUE))
  vapply(m, function(hit) {
    if (length(hit) < 2L || !nzchar(hit[2])) NA_character_ else sprintf("%03dum", as.integer(hit[2]))
  }, character(1))
}

#' Rank Visium HD bin resolutions so cellular-scale bins precede 2 um sub-cellular grids
#' @noRd
.spatial_bin_rank <- function(text) {
  tag <- .spatial_bin_tag(text)
  ifelse(is.na(tag) | tag == "016um", 0L, ifelse(tag == "008um", 1L, 2L))
}

#' Whether a tar archive name marks raw microscopy images
#' @noRd
.is_image_archive <- function(names) {
  low <- tolower(basename(names))
  grepl("(rawimage|(^|[._-])(images?|he_images?|morphology_mip)([._-]|\\.))", low) &
    !.has_any(low, .counts_name_hints)
}

.spatial_sidecar_pattern <- paste0(
  "(^|[._-])(detected_transcripts|transcripts|tx_file|cell_boundaries|",
  "nucleus_boundaries|polygons|fov_positions|probe_set|probe_panel|",
  "slide_file|micron_to_mosaic_pixel_transform|imagealignment|alignment_file|",
  "loupe|molecule_info|feature_slice)([._-]|$)"
)

#' @noRd
.is_spatial_sidecar <- function(low) {
  grepl(.spatial_sidecar_pattern, low) & !.has_any(low, .counts_name_hints)
}

.sidecar_names <- c(
  "readme", "md5sum",
  # MAGE-TAB descriptors of an ArrayExpress or GEA experiment
  ".idf.txt", ".sdrf.txt",
  "tissue_positions", "scalefactors", "web_summary", "metrics_summary",
  # tables with no counts
  "clonotypes", "deseq2", "feature_ref", ".maf.",
  # cellranger-dna copy number, with no gene counts
  "cnv_data.h5",
  # receptor clonotypes of a sample
  "_tcr.csv", "_tcr.tsv", "_tcr.txt", "_bcr.csv", "_bcr.tsv", "_bcr.txt"
)

#' @noRd
.barcode_names <- c(
  "barcodes.tsv", "barcodes.csv", "barcodes.txt", "_barcodes.", ".barcodes.",
  # R exports the dimnames of a genes-by-cells matrix as two tables
  "_colnames."
)

#' @noRd
# Protein panels use proteins as row labels. The accessibility atlas uses .txt.
# cellranger-atac rows are peaks.bed. A lone peak list makes no unit
.feature_names <- c(
  "features.tsv", "genes.tsv", "features.csv", "genes.csv",
  "features.txt", "genes.txt",
  "proteins.tsv", "proteins.csv", ".proteins.", "_proteins.",
  "peaks.bed", "_rownames."
)

#' @noRd
# specific before generic: the loop keeps the first token a name ends with,
# so matrix.mtx must precede the bare mtx
.role_tokens <- c(
  "matrix.mtx", "barcodes.tsv", "features.tsv", "genes.tsv",
  "barcodes.csv", "features.csv", "genes.csv", "matrix.csv",
  "barcodes.txt", "features.txt", "genes.txt",
  "proteins.tsv", "proteins.csv", "proteins.txt", "peaks.bed", "mtx"
)

#' @noRd
.tenx_dir_pattern <- "(filtered|raw)_(feature_bc_matrix|gene_bc_matrices|peak_bc_matrix)"

#' @noRd
.has_any <- function(x, needles) {
  out <- rep(FALSE, length(x))
  for (needle in needles) {
    out <- out | grepl(needle, x, fixed = TRUE)
  }
  out
}

#' `endsWith()` returns `NA` for an `NA` name. `grepl()` returns `FALSE`.
#' @noRd
.ends_any <- function(x, suffixes) {
  out <- rep(FALSE, length(x))
  known <- !is.na(x)
  for (suffix in suffixes) {
    out <- out | (known & endsWith(x, suffix))
  }
  out
}

#' @noRd
.strip_compression <- function(x) {
  sub("\\.(gz|bgz|bz2|xz)$", "", x, ignore.case = TRUE)
}

#' What a supplementary file is
#'
#' Names the role from the filename, before download.
#'
#' @param name A file name or URL.
#'
#' @return One of `"mtx"`, `"barcodes"`, `"features"`, `"h5"`, `"h5ad"`,
#'   `"h5mu"`, `"loom"`, `"rds"`, `"rcc"`, `"dcc"`, `"table"`, `"tar"`,
#'   `"metadata"` or `"skip"`.
#'
#' @export
#' @examples
#' FileRole("GSM123_matrix.mtx.gz")
#' FileRole("GSM123_barcodes.tsv.gz")
#' FileRole("GSE1_cell_metadata.csv.gz")
#' FileRole("GSM1_fragments.tsv.gz")
#' FileRole("GSM4567420_01_NAS5.RCC.gz")
file_role <- function(name) {
  low <- tolower(basename(name))
  stem <- .strip_compression(low)
  role <- rep("skip", length(low))
  todo <- rep(TRUE, length(low))

  hit <- todo & .has_any(low, .barcode_names)
  role[hit] <- "barcodes"
  todo[hit] <- FALSE

  hit <- todo & .has_any(low, .feature_names)
  role[hit] <- "features"
  todo[hit] <- FALSE

  hit <- todo & .has_any(stem, ".mtx")
  role[hit] <- "mtx"
  todo[hit] <- FALSE

  hit <- todo &
    .ends_any(stem, c(".csv", ".tsv", ".txt", ".tab", ".rds", ".rda", ".rdata")) &
    .has_any(low, .meta_name_hints) &
    # "..._Raw_Counts_metaData.csv" annotates the counts that it names
    (!.has_any(low, .counts_name_hints) | grepl("[._-]meta[._-]?data\\.[a-z]+$", stem))
  role[hit] <- "metadata"
  todo[hit] <- FALSE

  # Parquet per-cell metadata (Xenium cells.parquet, Visium HD Metadata.parquet)
  parquet_stem <- ifelse(endsWith(stem, ".parquet"), substr(stem, 1L, nchar(stem) - 8L), "")
  hit <- todo &
    endsWith(stem, ".parquet") &
    !.has_any(low, .sidecar_names) &
    !.is_spatial_sidecar(low) &
    !.has_any(low, .counts_name_hints) &
    (.has_any(low, .meta_name_hints) | grepl(.loose_annotation, parquet_stem))
  role[hit] <- "metadata"
  todo[hit] <- FALSE

  # fragments go through .is_fragments so the two spellings cannot diverge
  hit <- todo & (.has_any(low, .sidecar_names) | .is_spatial_sidecar(low) | .is_fragments(low))
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, ".h5ad")
  role[hit] <- "h5ad"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, ".h5mu")
  role[hit] <- "h5mu"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, ".loom")
  role[hit] <- "loom"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, c(".h5", ".hdf5"))
  role[hit] <- "h5"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, c(".rds", ".rda", ".rdata"))
  role[hit] <- "rds"
  todo[hit] <- FALSE

  # NanoString nCounter (.RCC) and GeoMx DSP (.dcc)
  hit <- todo & .ends_any(stem, ".rcc")
  role[hit] <- "rcc"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, ".dcc")
  role[hit] <- "dcc"
  todo[hit] <- FALSE

  # a zip is read as a tar is
  hit <- todo & (.has_any(stem, ".tar") | .ends_any(stem, c(".tgz", ".zip")))
  role[hit] <- "tar"
  todo[hit] <- FALSE

  hit <- todo & .ends_any(stem, c(".csv", ".tsv", ".txt", ".tab"))
  role[hit] <- "table"

  role
}

#' Whether a table's name ends in a generic annotation word
#'
#' `.group_units()` reads such a table as per-cell annotation only when the
#' same record also ships a single-cell matrix. `file_role()` alone leaves it
#' a table.
#' @noRd
.is_loose_annotation <- function(name) {
  low <- tolower(basename(name))
  stem <- .strip_compression(low)
  .ends_any(stem, c(".csv", ".tsv", ".txt", ".tab")) &
    grepl(.loose_annotation, substr(stem, 1L, nchar(stem) - 4L)) &
    !.has_any(low, .counts_name_hints)
}

#' The cell and gene files a matrix file is named after
#'
#' A submitter's own names for a sparse matrix: "pbmc_count_matrix.mtx" with
#' "pbmc_cell.tsv" and "pbmc_gene.tsv". `NULL` unless exactly one of each
#' shares the matrix's stem.
#' @noRd
.named_triplet <- function(matrix, names) {
  low <- function(x) .strip_compression(tolower(basename(x)))
  stem <- sub("[._-]?(counts?)?[._-]?(matrix)?\\.(mtx|txt|tsv)$", "", low(matrix))
  if (!nzchar(stem) || identical(stem, low(matrix))) {
    return(NULL)
  }
  others <- names[names != matrix & startsWith(low(names), stem)]
  tail <- substring(low(others), nchar(stem) + 1L)
  pick <- function(word, more) {
    qualified <- grepl(paste0("^[._-]?(", word, ")s?[._-]?(", more, ")\\.(tsv|csv|txt)$"), tail)
    plain <- grepl(paste0("^[._-]?(", word, ")s?[._-]?\\.(tsv|csv|txt)$"), tail)
    # beside "pbmc_cell.tsv", a "pbmc_cell_metadata.tsv" is annotation
    others[if (sum(plain | qualified) > 1L) plain else plain | qualified]
  }
  cell <- pick("cell|barcode", "meta(data)?|names?|info|ids?")
  gene <- pick("gene|feature", "names?|info|ids?|symbols?")
  if (length(cell) != 1L || length(gene) != 1L) {
    return(NULL)
  }
  c(cell, gene)
}

#' Shared key for the files of one 10x unit
#'
#' CellRanger directories win. Otherwise strip compression and role tokens.
#' Matching stems place `matrix.mtx`, `barcodes.tsv`, and `features.tsv` together.
#'
#' @param name A file name or path.
#'
#' @return The grouping key.
#'
#' @export
#' @examples
#' GroupKey("GSM123_pbmc_matrix.mtx.gz")
#' GroupKey("GSM123/filtered_feature_bc_matrix/matrix.mtx.gz")
group_key <- function(name) {
  low <- .strip_compression(tolower(basename(name)))

  token_len <- rep(NA_integer_, length(low))
  for (token in .role_tokens) {
    hit <- is.na(token_len) & endsWith(low, token)
    token_len[hit] <- nchar(token)
  }
  out <- low
  stripped <- !is.na(token_len)
  out[stripped] <- sub(
    "[._-]+$", "",
    substr(low[stripped], 1, nchar(low[stripped]) - token_len[stripped])
  )

  nested <- which(grepl("/", name, fixed = TRUE))
  for (i in nested) {
    p <- strsplit(name[i], "/", fixed = TRUE)[[1]]
    dir_hit <- which(grepl(.tenx_dir_pattern, p[-length(p)], ignore.case = TRUE))
    if (length(dir_hit) > 0) {
      out[i] <- tolower(paste(p[seq_len(dir_hit[1])], collapse = "/"))
    }
  }
  out
}

#' CellRanger filtered output
#'
#' Tests whether a file name marks CellRanger filtered output.
#' [seqout_counts()] ranks a filtered unit before a raw one.
#'
#' @param name A file name.
#'
#' @return `TRUE` when the name marks filtered output.
#'
#' @export
#' @examples
#' IsFiltered("GSM1_filtered_feature_bc_matrix.h5")
#' IsFiltered("GSM1_raw_feature_bc_matrix.h5")
is_filtered <- function(name) {
  low <- tolower(name)
  grepl("filtered", low, fixed = TRUE) & !grepl("unfiltered", low, fixed = TRUE)
}

#' Whether a file name marks a normalised matrix (raw wins when both appear)
#' @noRd
.is_normalised <- function(name) {
  low <- tolower(basename(name))
  grepl("norm|scaled", low) & !grepl("(^|[._-])raw([._-]|$)", low) &
    !grepl("abnorm|nonnorm|unnorm", low)
}

#' @noRd
# Modality order and CellRanger feature mappings.
# filter_type selects rows. feature_types maps classes back to assays.
# hto selects Antibody Capture but is inferred only from Multiplexing Capture.
.modalities <- list(
  rna = list(
    assay = "RNA", filter_type = "Gene Expression",
    feature_types = "gene expression",
    tokens = c("_rna", "rna_", "gex", "geneexp")
  ),
  adt = list(
    assay = "ADT", filter_type = "Antibody Capture",
    feature_types = "antibody capture",
    tokens = c("_adt", "adt_", "antibod", "_ab_", "_prot", "citeseq")
  ),
  hto = list(
    assay = "HTO", filter_type = "Antibody Capture",
    feature_types = "multiplexing capture",
    tokens = c("_hto", "hto_", "hashing", "hashtag")
  ),
  atac = list(
    assay = "ATAC", filter_type = "Peaks",
    feature_types = "peaks",
    tokens = c("_atac", "atac_", "peak")
  )
)

.modality_tokens <- lapply(.modalities, `[[`, "tokens")

#' The CellRanger feature class to keep for an assay
#' @noRd
.assay_feature_type <- function(assay) .modalities[[assay]]$filter_type

#' The assay name an object carries for a modality
#' @noRd
.assay_name <- function(modality) {
  .modalities[[modality]]$assay %||% toupper(modality)
}

#' The modality a CellRanger feature class reads back as, or NA
#' @noRd
.feature_type_modality <- function(types) {
  lookup <- stats::setNames(
    rep(names(.modalities), lengths(lapply(.modalities, `[[`, "feature_types"))),
    unlist(lapply(.modalities, `[[`, "feature_types"), use.names = FALSE)
  )
  unname(lookup[tolower(trimws(as.character(types)))])
}

#' Modalities in carrying order, anything unrecognised last
#' @noRd
.modal_order <- function(mods) {
  c(intersect(names(.modalities), mods), setdiff(mods, names(.modalities)))
}

#' Tokens hold no regex metacharacters, so alternation matches each in turn.
#' @noRd
.modality_patterns <- vapply(
  names(.modality_tokens),
  # "external" and "maternal" hold "rna" too
  function(assay) paste(c(if (assay == "rna") "(?<![eu])rna" else assay, .modality_tokens[[assay]]), collapse = "|"),
  character(1)
)

#' @noRd
.modality_in_vec <- function(text) {
  low <- tolower(text)
  out <- rep(NA_character_, length(low))
  todo <- rep(TRUE, length(low))
  for (assay in names(.modality_patterns)) {
    if (!any(todo)) {
      break
    }
    hit <- todo
    hit[todo] <- grepl(.modality_patterns[[assay]], low[todo], perl = TRUE)
    out[hit] <- assay
    todo[hit] <- FALSE
  }
  out
}

#' `assay` is the one requested modality. A per-unit vector here means a
#' caller read the units table's column instead of the handle.
#' @noRd
.check_assay <- function(assay) {
  if (!is.null(assay) && !(length(assay) == 1L && (is.character(assay) || is.na(assay)))) {
    cli::cli_abort(
      "{.arg assay} must be one modality name or {.code NULL}, not length {length(assay)}."
    )
  }
}

#' @noRd
.modality_rank <- function(text, assay) {
  found <- .modality_in_vec(text)
  .check_assay(assay)
  if (is.null(assay) || is.na(assay)) {
    return(rep(1L, length(found)))
  }
  ifelse(is.na(found), 1L, ifelse(found == assay, 0L, 2L))
}
