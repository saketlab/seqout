# seqout 0.3.0

## New functions

Each function also has a `snake_case` name.

* `ProjectSimilar()` and `d$similar` find the studies nearest to a study.
* `ConvertAccessions()` converts accessions between archives.
* `SeqoutSearchNL()` searches with one English sentence (`"human PBMC 10x from 2023"`).
* `OntologyMatch()` matches free-text labels (`"CD14 Mono"`) to ontology terms. `OntologySearch()` finds terms by name, and `OntologyDescendants()` lists the identifiers below a term.
* `PoolCounts()` reads several studies into one `seqout_matrix` on their shared features.
* `NeighborAgreement()` gives the share of neighbouring cells that have the same label, across batches.
* `TissueMicrobes()`, `ListSampleValues()`, `SearchInvestigators()` and `LastUpdated()`.
* `InstallAria2c()` installs a pinned `aria2c`.
* `SeqoutExample()` gives the path of an example file that the package ships.

## Search and metadata

* `SeqoutSearch()` accepts `single_cell = TRUE` and `microbes = "found"` or `"none"`.
* `SeqoutGet()` adds the lazy fields `$sample_table`, `$fastqs`, `$similar` and `$single_cell`.
* `SampleSearch()` accepts `single_cell`, `microbe_tier` and `microbe_exclude_background`.
* `MapToOntology(fuzzy = TRUE)` matches labels as `OntologyMatch()` does.
* The country functions accept alpha-2 codes, alpha-3 codes and country names.
* `SeqoutSearch()` uses `published_at` before `updated_at` for date filters and for the sort by year.
* `LongreadProjects()` adds `q =`, and `is_single_cell =` replaces `single_cell =`.
* `SampleMicrobes()` sends `exclude_background`. The server ignored `include_background`.

## Counts

* `SeqoutListCounts()` accepts ArrayExpress (`E-MTAB-*`) and DDBJ GEA (`E-GEAD-*`) experiments.
* `Seqout2Seurat()` and `Seqout2SCE()` accept `genes =`, `gene_names = TRUE` and `sample = "first"`.
* `Seqout2Seurat(fragments = TRUE)` and `Seqout2SCE(fragments = TRUE)` attach the ATAC fragments table.
* The client reads `.loom`, `.h5mu`, `.RData`, SingleCellExperiment and Seurat v5 `.rds`, BD Rhapsody tables, featureCounts tables and cellranger-atac triplets.
* The client reads a `.zip` of a matrix directory, alone or inside a `.tar` (GSE187438).
* A `.mtx` beside several cell-name and gene-name files takes the files that have its lengths. `_rownames` and `_colnames` tables are gene and cell names (GSE207192).
* A study with no per-sample files has one preferred unit for each series-level file of the best rank (GSE234261). `Matrices()` reads all of them.
* The client skips clonotype and `_tcr`/`_bcr` tables, DESeq2 results, `feature_reference` tables, `.maf` files and cellranger-dna `cnv_data.h5` files. A table with a name that ends in `metaData` is annotation.
* For `.h5ad`, integer `layers/counts` or `raw/X` comes before a normalized `/X`.
* Deposited per-cell annotation goes into `meta.data` and `colData`. The join uses the cell barcode, across the usual barcode spellings.
* `sample_metadata = TRUE` gives each cell of a series-level matrix its GSM and sample characteristics.
* SpaceRanger coordinates and scale factors join onto `obs`. `Seqout2Seurat()` makes a `"Spatial"` assay with its image.

## Downloads

* Downloads use `aria2c` or `axel` when one is on the `PATH`. `SEQOUT_DOWNLOADER` selects the tool. The client always verifies checksums.
* When FTP is not available, the HTTPS retry continues a partial download.

# seqout 0.2.8

* Initial CRAN submission.
