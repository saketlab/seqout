.write_tiny_png <- function(path) {
  # a valid 4x4 RGB PNG, so no PNG package is needed
  raw_png <- as.raw(c(
    0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d,
    0x49, 0x48, 0x44, 0x52, 0x00, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x04,
    0x08, 0x02, 0x00, 0x00, 0x00, 0x26, 0x93, 0x09, 0x29, 0x00, 0x00, 0x00,
    0x10, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9c, 0x63, 0x38, 0x91, 0x62, 0x04,
    0x47, 0x0c, 0xc4, 0x71, 0x00, 0x42, 0x72, 0x15, 0xe1, 0x21, 0x1b, 0x13,
    0x6b, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e, 0x44, 0xae, 0x42, 0x60,
    0x82
  ))
  writeBin(raw_png, path)
  path
}

.write_parquet_fixture <- function(df, path) {
  drv <- if ("shared_home" %in% names(formals(duckdb::duckdb))) {
    duckdb::duckdb(dbdir = ":memory:", shared_home = FALSE)
  } else {
    duckdb::duckdb(dbdir = ":memory:")
  }
  con <- DBI::dbConnect(drv)
  on.exit(DBI::dbDisconnect(con, shutdown = TRUE), add = TRUE)
  DBI::dbWriteTable(con, "tbl", df)
  q_dst <- gsub("'", "''", path, fixed = TRUE)
  DBI::dbExecute(con, sprintf("COPY tbl TO '%s' (FORMAT PARQUET)", q_dst))
  path
}

.mock_local_counts <- function(accession, cache_dir, file_df) {
  env <- new.env(parent = emptyenv())
  env$files <- file_df
  env$n_samples <- length(unique(stats::na.omit(file_df$sample)))
  handle <- structure(
    list(
      con = NULL, accession = accession, assay = "rna",
      feature_type = "Gene Expression", cache_dir = cache_dir,
      progress = FALSE, cache = env
    ),
    class = "seqout_counts"
  )
  units <- .counts_units(handle, preferred_only = FALSE)
  out <- .units_tibble(units)
  structure(out, class = c("seqout_counts", class(out)), .counts_handle = handle)
}

test_that("Visium HD ranks cellular-scale bins ahead of 2um and stages tissue_positions.parquet", {
  skip_if_not_installed("Seurat")
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  skip_if_not_installed("DBI")
  skip_if_not_installed("duckdb")

  # 1. Multi-bin ranking: square_016um > square_008um > square_002um, molecule_info/feature_slice skipped
  raw_names <- c(
    "GSM1_binned_square_002um_barcodes.tsv.gz",
    "GSM1_binned_square_002um_features.tsv.gz",
    "GSM1_binned_square_002um_matrix.mtx.gz",
    "GSM1_binned_square_008um_barcodes.tsv.gz",
    "GSM1_binned_square_008um_features.tsv.gz",
    "GSM1_binned_square_008um_matrix.mtx.gz",
    "GSM1_binned_square_016um_barcodes.tsv.gz",
    "GSM1_binned_square_016um_features.tsv.gz",
    "GSM1_binned_square_016um_matrix.mtx.gz",
    "GSM1_molecule_info.h5",
    "GSM1_feature_slice.h5"
  )
  roles <- file_role(raw_names)
  expect_identical(roles[10:11], c("skip", "skip"))
  kept <- which(roles != "skip")
  tbl <- tibble::tibble(
    url = paste0("https://h/", raw_names[kept]),
    role = roles[kept], sample = "GSM1", platform = NA_character_,
    member = NA_character_, name = raw_names[kept]
  )
  units <- .group_units(tbl, "GSM1", "rna")
  expect_equal(length(units), 3L)
  pref <- Filter(function(u) isTRUE(u$preferred), units)
  expect_equal(length(pref), 1L)
  expect_match(pref[[1]]$label, "016um")

  # 2. Parquet tissue_positions + bin-scoped spatial asset staging -> Read10X_Image()
  cache <- tempfile("vhd_")
  on.exit(unlink(cache, recursive = TRUE), add = TRUE)
  dir.create(cache)
  bcs <- c("s_016um_00001_00001-1", "s_016um_00001_00002-1")
  writeLines(
    c("%%MatrixMarket matrix coordinate integer general", "2 2 2", "1 1 5", "2 2 7"),
    file.path(cache, "GSM1_square_016um_matrix.mtx")
  )
  writeLines(bcs, file.path(cache, "GSM1_square_016um_barcodes.tsv"))
  writeLines(
    c("G1\tG1\tGene Expression", "G2\tG2\tGene Expression"),
    file.path(cache, "GSM1_square_016um_features.tsv")
  )
  .write_parquet_fixture(
    data.frame(
      barcode = bcs, in_tissue = c(1L, 1L), array_row = c(1L, 1L), array_col = c(1L, 2L),
      pxl_row_in_fullres = c(10.0, 20.0), pxl_col_in_fullres = c(30.0, 40.0),
      stringsAsFactors = FALSE
    ),
    file.path(cache, "GSM1_square_016um_tissue_positions.parquet")
  )
  # Wrong-bin 002um positions must be ignored for the 016um unit
  .write_parquet_fixture(
    data.frame(
      barcode = c("s_002um_00001_00001-1"), in_tissue = 1L, array_row = 1L, array_col = 1L,
      pxl_row_in_fullres = 999.0, pxl_col_in_fullres = 999.0, stringsAsFactors = FALSE
    ),
    file.path(cache, "GSM1_square_002um_tissue_positions.parquet")
  )
  writeLines(
    '{"spot_diameter_fullres":16.0,"tissue_lowres_scalef":0.05,"fiducial_diameter_fullres":25.0,"tissue_hires_scalef":0.2}',
    file.path(cache, "GSM1_square_016um_scalefactors_json.json")
  )
  .write_tiny_png(file.path(cache, "GSM1_tissue_lowres_image.png"))

  fnames <- list.files(cache)
  file_df <- tibble::tibble(
    url = file.path(cache, fnames), role = file_role(fnames),
    sample = "GSM1", platform = NA_character_, member = NA_character_, name = fnames
  )
  counts <- .mock_local_counts("GSM1", cache, file_df)
  sp <- Seqout2Seurat(counts, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(sp), "Spatial")
  expect_identical(SeuratObject::Images(sp), "GSM1")
  expect_equal(nrow(SeuratObject::GetTissueCoordinates(sp)), 2L)
  expect_true(file.exists(file.path(cache, "GSM1_016um.spatial", "tissue_positions.csv")))
})

test_that("Xenium cells.parquet, CosMx exprMat, MERSCOPE 128-bit IDs, Slide-seq, Curio, DBiT, and GeoMx build Spatial Seurat objects", {
  skip_if_not_installed("Seurat")
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  skip_if_not_installed("DBI")
  skip_if_not_installed("duckdb")

  # 1. 10x Xenium: mtx + cells.parquet (transcripts.parquet skipped)
  xdir <- tempfile("xen_")
  on.exit(unlink(xdir, recursive = TRUE), add = TRUE)
  dir.create(xdir)
  writeLines(
    c("%%MatrixMarket matrix coordinate integer general", "2 3 3", "1 1 4", "2 2 6", "1 3 2"),
    file.path(xdir, "GSM10_matrix.mtx")
  )
  writeLines(c("aaa-1", "bbb-1", "ccc-1"), file.path(xdir, "GSM10_barcodes.tsv"))
  writeLines(
    c("EPCAM\tEPCAM\tGene Expression", "PTPRC\tPTPRC\tGene Expression"),
    file.path(xdir, "GSM10_features.tsv")
  )
  .write_parquet_fixture(
    data.frame(
      cell_id = c("aaa-1", "bbb-1", "ccc-1"),
      x_centroid = c(100.5, 110.5, 120.5),
      y_centroid = c(200.2, 210.2, 220.2),
      cell_area = c(45.0, 50.0, 55.0),
      stringsAsFactors = FALSE
    ),
    file.path(xdir, "GSM10_cells.parquet")
  )
  .write_parquet_fixture(data.frame(x = 1:3), file.path(xdir, "GSM10_transcripts.parquet"))
  xf <- list.files(xdir)
  expect_identical(file_role("GSM10_transcripts.parquet"), "skip")
  expect_identical(file_role("GSM10_cells.parquet"), "metadata")
  xc <- .mock_local_counts("GSM10", xdir, tibble::tibble(
    url = file.path(xdir, xf), role = file_role(xf), sample = "GSM10",
    platform = NA_character_, member = NA_character_, name = xf
  ))
  x_seu <- Seqout2Seurat(xc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(x_seu), "Spatial")
  expect_identical(SeuratObject::Images(x_seu), "GSM10")
  expect_equal(nrow(SeuratObject::GetTissueCoordinates(x_seu)), 3L)
  expect_s3_class(Seurat::SpatialFeaturePlot(x_seu, features = "nCount_Spatial"), "gg")
  expect_s3_class(Seurat::ImageFeaturePlot(x_seu, features = "nCount_Spatial"), "gg")

  # 2. NanoString CosMx SMI: fov,cell_ID exprMat (the human gene GC is kept) + c_<slide>_<fov>_<cell_ID> metadata
  cdir <- tempfile("cosmx_")
  on.exit(unlink(cdir, recursive = TRUE), add = TRUE)
  dir.create(cdir)
  writeLines(
    c("fov,cell_ID,A1BG,GC,EPCAM", "12,1,3,5,0", "12,2,0,2,8", "13,1,1,0,4"),
    file.path(cdir, "GSM20_exprMat_file.csv")
  )
  writeLines(
    c(
      "cell,fov,CenterX_global_px,CenterY_global_px,cell_type",
      "c_1_12_1,12,1050,2050,Epithelial",
      "c_1_12_2,12,1080,2090,T_cell",
      "c_1_13_1,13,3100,4100,Macrophage"
    ),
    file.path(cdir, "GSM20_metadata_file.csv")
  )
  cf <- list.files(cdir)
  cc <- .mock_local_counts("GSM20", cdir, tibble::tibble(
    url = file.path(cdir, cf), role = file_role(cf), sample = "GSM20",
    platform = NA_character_, member = NA_character_, name = cf
  ))
  c_seu <- Seqout2Seurat(cc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(c_seu), "Spatial")
  expect_true("GC" %in% rownames(c_seu))
  expect_equal(nrow(c_seu), 3L)
  expect_equal(ncol(c_seu), 3L)
  expect_identical(unname(c_seu$cell_type), c("Epithelial", "T_cell", "Macrophage"))
  expect_equal(unname(SeuratObject::GetTissueCoordinates(c_seu)$x), c(1050, 1080, 3100))

  # 3. Vizgen MERSCOPE / MERFISH: 39-digit 128-bit EntityIDs in cell_by_gene + cell_metadata
  mdir <- tempfile("mer_")
  on.exit(unlink(mdir, recursive = TRUE), add = TRUE)
  dir.create(mdir)
  id1 <- "137468982867846932712813558794131345991"
  id2 <- "137468982867846932712813558794131345992"
  writeLines(
    c(",Acta2,Ccl21a,Ifit3", paste0(id1, ",4,0,1"), paste0(id2, ",0,7,2")),
    file.path(mdir, "GSM30_cell_by_gene.csv")
  )
  writeLines(
    c(",fov,volume,center_x,center_y", paste0(id1, ",0,310.5,512.25,612.75"), paste0(id2, ",0,295.0,530.5,640.0")),
    file.path(mdir, "GSM30_cell_metadata.csv")
  )
  writeLines("1,0,0\n0,1,0\n0,0,1", file.path(mdir, "GSM30_micron_to_mosaic_pixel_transform.csv"))
  mf <- list.files(mdir)
  expect_identical(file_role("GSM30_micron_to_mosaic_pixel_transform.csv"), "skip")
  mc <- .mock_local_counts("GSM30", mdir, tibble::tibble(
    url = file.path(mdir, mf), role = file_role(mf), sample = "GSM30",
    platform = NA_character_, member = NA_character_, name = mf
  ))
  m_seu <- Seqout2Seurat(mc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(m_seu), "Spatial")
  expect_identical(colnames(m_seu), paste0("GSM30_", c(id1, id2)))
  expect_equal(unname(SeuratObject::GetTissueCoordinates(m_seu)$x), c(512.25, 530.5))

  # 4. Curio Seeker / Slide-seq: headerless 3-column bead_coordinates.txt + rawimage.tar demotion
  sdir <- tempfile("curio_")
  on.exit(unlink(sdir, recursive = TRUE), add = TRUE)
  dir.create(sdir)
  bc1 <- "CTTTGCCCCTTAGN"
  bc2 <- "AAACCTGAGAAACC"
  writeLines(
    c(paste("GENE", bc1, bc2, sep = "\t"), "G1\t5\t0", "G2\t1\t9"),
    file.path(sdir, "GSM40_digital_expression.txt")
  )
  writeLines(
    c(paste(bc1, "5427.1", "2005.8", sep = "\t"), paste(bc2, "5500.4", "2100.2", sep = "\t")),
    file.path(sdir, "GSM40_bead_coordinates.txt")
  )
  writeLines("not_used", file.path(sdir, "GSM40_puck_rawimage.tar.gz"))
  sf <- list.files(sdir)
  sc <- .mock_local_counts("GSM40", sdir, tibble::tibble(
    url = file.path(sdir, sf), role = file_role(sf), sample = "GSM40",
    platform = NA_character_, member = NA_character_, name = sf
  ))
  expect_identical(sc$format[sc$preferred], "table")
  s_seu <- Seqout2Seurat(sc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(s_seu), "Spatial")
  expect_equal(unname(SeuratObject::GetTissueCoordinates(s_seu)$x), c(5427.1, 5500.4))

  # 5. DBiT-seq: "<x>x<y>" spot grid coordinates in column 1
  ddir <- tempfile("dbit_")
  on.exit(unlink(ddir, recursive = TRUE), add = TRUE)
  dir.create(ddir)
  dbit_spots <- paste0(seq_len(40), "x", seq_len(40) + 5L)
  dbit_lines <- c("X\tPpp1r14c\tGc\tMthfd1l", paste0(dbit_spots, "\t2\t1\t0"))
  writeLines(dbit_lines, file.path(ddir, "GSM50_FFPE-1.tsv"))
  df_files <- list.files(ddir)
  dc <- .mock_local_counts("GSM50", ddir, tibble::tibble(
    url = file.path(ddir, df_files), role = file_role(df_files), sample = "GSM50",
    platform = NA_character_, member = NA_character_, name = df_files
  ))
  d_seu <- Seqout2Seurat(dc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(d_seu), "Spatial")
  expect_equal(ncol(d_seu), 40L)
  expect_equal(nrow(d_seu), 3L)
  expect_equal(unname(SeuratObject::GetTissueCoordinates(d_seu)$x[1:2]), c(1, 2))
  expect_equal(unname(SeuratObject::GetTissueCoordinates(d_seu)$y[1:2]), c(6, 7))

  # 6. NanoString GeoMx DSP: .dcc reader + .dcc-suffixed ROI metadata join
  dcc_file <- tempfile("roi_", fileext = ".dcc")
  on.exit(unlink(dcc_file), add = TRUE)
  writeLines(c(
    "<Header>", "FileVersion,0.02", "</Header>",
    "<Scan_Attributes>", "ID,DSP-1001-A01", "Plate_ID,1001", "Well,A01", "</Scan_Attributes>",
    "<NGS_Processing_Attributes>", "Raw,10000", "Aligned,9500", "umiQ30,0.99", "</NGS_Processing_Attributes>",
    "<Code_Summary>", "RTS001,25", "RTS002,42", "</Code_Summary>"
  ), dcc_file)
  parsed_dcc <- .read_dcc(dcc_file)
  expect_equal(dim(parsed_dcc$X), c(1L, 2L))
  expect_identical(rownames(parsed_dcc$obs), "DSP-1001-A01")
  expect_equal(parsed_dcc$obs$ngs_Aligned, 9500)

  gdir <- tempfile("geomx_")
  on.exit(unlink(gdir, recursive = TRUE), add = TRUE)
  dir.create(gdir)
  writeLines(
    c("%%MatrixMarket matrix coordinate integer general", "2 2 2", "1 1 12", "2 2 19"),
    file.path(gdir, "GSE60_matrix.mtx")
  )
  writeLines(c("DSP-1001-A01", "DSP-1001-A02"), file.path(gdir, "GSE60_barcodes.tsv"))
  writeLines(c("CD8A\tCD8A", "CD4\tCD4"), file.path(gdir, "GSE60_features.tsv"))
  writeLines(
    c(
      "Sample_ID,ROI.Coordinate.X,ROI.Coordinate.Y,segment",
      "DSP-1001-A01.dcc,4500,8200,PanCK",
      "DSP-1001-A02.dcc,4900,8600,CD45"
    ),
    file.path(gdir, "GSE60_metadata.csv")
  )
  gf <- list.files(gdir)
  gc <- .mock_local_counts("GSE60", gdir, tibble::tibble(
    url = file.path(gdir, gf), role = file_role(gf), sample = NA_character_,
    platform = NA_character_, member = NA_character_, name = gf
  ))
  g_seu <- Seqout2Seurat(gc, progress = FALSE)
  expect_identical(SeuratObject::DefaultAssay(g_seu), "Spatial")
  expect_equal(unname(SeuratObject::GetTissueCoordinates(g_seu)$x), c(4500, 4900))
})

test_that("spatial .h5ad, SpatialExperiment .rds, Seurat @images .rds, and multi-sample FOVs roundtrip", {
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")

  # 1. Multi-sample spatial binding creates one FOV slice per sample
  a <- mock_matrix(
    demo_X(),
    data.frame(x_centroid = c(10, 20), y_centroid = c(30, 40), row.names = c("c1", "c2"))
  )
  a$sample <- "GSM1"
  b <- mock_matrix(
    demo_X(),
    data.frame(x_centroid = c(50, 60), y_centroid = c(70, 80), row.names = c("c1", "c2"))
  )
  b$sample <- "GSM2"
  bound <- .bind_units(list(GSM1 = a, GSM2 = b))
  m_seu <- Seqout2Seurat(bound)
  expect_identical(SeuratObject::DefaultAssay(m_seu), "Spatial")
  expect_identical(SeuratObject::Images(m_seu), c("GSM1", "GSM2"))

  # 2. Seurat .rds with native @images preserves FOV in Seqout2Seurat()
  rds_p <- tempfile("sp_seu_", fileext = ".rds")
  on.exit(unlink(rds_p), add = TRUE)
  saveRDS(m_seu, rds_p)
  parsed_seu <- .read_rds(rds_p)
  expect_true(is.list(parsed_seu$spatial_images))
  expect_true(all(c("spatial_x", "spatial_y") %in% names(parsed_seu$obs)))

  # 3. SpatialExperiment-style SingleCellExperiment .rds extracts int_colData$spatialCoords
  if (requireNamespace("SingleCellExperiment", quietly = TRUE)) {
    spe <- SingleCellExperiment::SingleCellExperiment(assays = list(counts = demo_X()))
    spe@int_colData[["spatialCoords"]] <- matrix(
      c(11, 22, 33, 44),
      nrow = 2, dimnames = list(c("c1", "c2"), c("x", "y"))
    )
    spe_p <- tempfile("spe_", fileext = ".rds")
    on.exit(unlink(spe_p), add = TRUE)
    saveRDS(spe, spe_p)
    rdir <- tempfile("spe_dir_")
    on.exit(unlink(rdir, recursive = TRUE), add = TRUE)
    dir.create(rdir)
    file.copy(spe_p, file.path(rdir, "GSM70_spe.rds"))
    rc <- .mock_local_counts("GSM70", rdir, tibble::tibble(
      url = file.path(rdir, "GSM70_spe.rds"), role = "rds", sample = "GSM70",
      platform = NA_character_, member = NA_character_, name = "GSM70_spe.rds"
    ))
    spe_seu <- Seqout2Seurat(rc, progress = FALSE)
    expect_identical(SeuratObject::DefaultAssay(spe_seu), "Spatial")
    expect_equal(unname(SeuratObject::GetTissueCoordinates(spe_seu)$x), c(11, 22))
  }

  # 4. .h5ad with /obsm/spatial extracts spatial_x, spatial_y
  if (requireNamespace("hdf5r", quietly = TRUE)) {
    h5p <- tempfile("sp_", fileext = ".h5ad")
    on.exit(unlink(h5p), add = TRUE)
    h5 <- hdf5r::H5File$new(h5p, mode = "w")
    h5[["X"]] <- matrix(c(1, 0, 2, 0, 3, 4), nrow = 3, ncol = 2)
    obs_g <- h5$create_group("obs")
    obs_g[["_index"]] <- c("c1", "c2")
    hdf5r::h5attr(obs_g, "_index") <- "_index"
    var_g <- h5$create_group("var")
    var_g[["_index"]] <- c("G1", "G2", "G3")
    hdf5r::h5attr(var_g, "_index") <- "_index"
    obsm_g <- h5$create_group("obsm")
    obsm_g[["spatial"]] <- matrix(c(101, 201, 102, 202), nrow = 2, ncol = 2)
    h5$close_all()

    hdir <- tempfile("h5ad_sp_")
    on.exit(unlink(hdir, recursive = TRUE), add = TRUE)
    dir.create(hdir)
    file.copy(h5p, file.path(hdir, "GSM80_sp.h5ad"))
    hc <- .mock_local_counts("GSM80", hdir, tibble::tibble(
      url = file.path(hdir, "GSM80_sp.h5ad"), role = "h5ad", sample = "GSM80",
      platform = NA_character_, member = NA_character_, name = "GSM80_sp.h5ad"
    ))
    h_seu <- Seqout2Seurat(hc, progress = FALSE)
    expect_identical(SeuratObject::DefaultAssay(h_seu), "Spatial")
    expect_equal(nrow(SeuratObject::GetTissueCoordinates(h_seu)), 2L)
  }
})

test_that("MCP-discovered real GEO spatial datasets work across technologies in Seqout2Seurat", {
  skip_on_cran()
  skip_if_offline()
  skip_if_not(
    identical(Sys.getenv("SEQOUT_TEST_DOWNLOADS"), "true"),
    "Set SEQOUT_TEST_DOWNLOADS=true to run multi-technology GEO spatial downloads"
  )
  skip_if_not_installed("Seurat")
  skip_if_not_installed("SeuratObject")
  skip_if_not_installed("Matrix")
  skip_if_not_installed("DBI")
  skip_if_not_installed("duckdb")

  # 1. Manifest checks on Visium HD (Parquet metadata + multi-bin ranking) and Stereo-seq
  vhd1 <- SeqoutListCounts("GSM8594567", progress = FALSE)
  expect_true(any(vhd1$preferred & vhd1$format == "10x_h5" & vhd1$has_metadata))

  vhd2 <- SeqoutListCounts("GSM9324328", progress = FALSE)
  expect_match(vhd2$unit[vhd2$preferred], "016um")
  expect_false(any(grepl("molecule_info|feature_slice", vhd2$unit)))

  stereo <- SeqoutListCounts("GSM9038419", progress = FALSE)
  expect_true(all(stereo$has_metadata[stereo$preferred]))

  # 2. End-to-end download + Seqout2Seurat + SpatialFeaturePlot across technologies
  cases <- list(
    list(acc = "GSM9937015", samp = NULL, min_genes = 10000L), # Visium v2 CytAssist
    list(acc = "GSM10064440", samp = NULL, min_genes = 300L), # 10x Xenium (cells.parquet.gz)
    list(acc = "GSE346380", samp = NULL, min_genes = 6000L), # NanoString CosMx SMI
    list(acc = "GSM9613077", samp = NULL, min_genes = 300L), # Vizgen MERSCOPE / MERFISH
    list(acc = "GSE289299", samp = "GSM8788640", min_genes = 10000L), # Curio Seeker
    list(acc = "GSM4745615", samp = NULL, min_genes = 10000L), # DBiT-seq (<x>x<y> grid)
    list(acc = "GSE278436", samp = NULL, min_genes = 10000L) # NanoString GeoMx DSP
  )

  for (cs in cases) {
    cache <- tempfile(paste0("mcp_", cs$acc, "_"))
    on.exit(unlink(cache, recursive = TRUE), add = TRUE)
    counts <- SeqoutListCounts(cs$acc, cache_dir = cache, progress = FALSE)
    sp <- Seqout2Seurat(counts, sample = cs$samp, max_cells = 250L, progress = FALSE)
    expect_s4_class(sp, "Seurat")
    expect_identical(SeuratObject::DefaultAssay(sp), "Spatial", info = cs$acc)
    expect_true(length(SeuratObject::Images(sp)) >= 1L, info = cs$acc)
    expect_gte(nrow(sp), cs$min_genes)
    expect_gte(nrow(SeuratObject::GetTissueCoordinates(sp)), 10L)
    p <- Seurat::SpatialFeaturePlot(sp, features = "nCount_Spatial")
    expect_s3_class(p, "gg")
  }

  # 3. Real GeoMx DSP .dcc.gz single-ROI file (GSM9442470)
  dcc_cache <- tempfile("mcp_dcc_")
  on.exit(unlink(dcc_cache, recursive = TRUE), add = TRUE)
  dcc_counts <- SeqoutListCounts("GSM9442470", cache_dir = dcc_cache, progress = FALSE)
  expect_identical(dcc_counts$format[dcc_counts$preferred], "dcc")
  dcc_m <- SeqoutMatrix(dcc_counts, progress = FALSE)
  expect_equal(ncol(dcc_m$X), 1L)
  expect_gt(nrow(dcc_m$X), 10000L)
})

test_that("a Visium HD positions table is copied to CSV with its values intact", {
  skip_if_not_installed("duckdb")
  skip_if_not_installed("DBI")
  dir <- withr::local_tempdir()
  pos <- data.frame(
    barcode = c("s_016um_00001_00001-1", "s_016um_00001_00002-1", "s_016um_00002_00001-1"),
    in_tissue = c(1L, 0L, 1L), array_row = c(1L, 1L, 2L), array_col = c(1L, 2L, 1L),
    pxl_row_in_fullres = c(1050.123456789012, 20, 0.1 + 0.2),
    pxl_col_in_fullres = c(2080.5, 1e6 + 0.25, 30),
    stringsAsFactors = FALSE
  )
  src <- file.path(dir, "tissue_positions.parquet")
  .write_parquet_fixture(pos, src)
  dst <- file.path(dir, "tissue_positions.csv")

  expect_identical(seqout:::.parquet_to_csv(src, dst), dst)
  expect_false(file.exists(paste0(dst, ".tmp")))
  expect_equal(utils::read.csv(dst, stringsAsFactors = FALSE), pos, tolerance = 0)
  # the table that went through a data frame and write.csv() before
  old <- file.path(dir, "old.csv")
  utils::write.csv(seqout:::.read_parquet_file(src), old, row.names = FALSE)
  expect_equal(
    utils::read.csv(dst, stringsAsFactors = FALSE),
    utils::read.csv(old, stringsAsFactors = FALSE)
  )

  skip_if_not_installed("Seurat")
  coords <- Seurat::Read10X_Coordinates(dst, filter.matrix = FALSE)
  expect_identical(rownames(coords), pos$barcode)
  expect_equal(coords$imagerow, pos$pxl_row_in_fullres)
  expect_equal(coords$imagecol, pos$pxl_col_in_fullres)
})
