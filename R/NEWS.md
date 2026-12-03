# seqout 0.3.0

## New functions

Each function also has a `snake_case` name.

* `SeqoutSearchNL()` searches with one English sentence.
* `OntologyMatch()` matches free-text labels (`"CD14 Mono"`) to ontology terms. `OntologySearch()` and `OntologyDescendants()` find terms.
* `ProjectSimilar()` finds the studies nearest to a study. `ConvertAccessions()` converts accessions between archives.
* `PoolCounts()` reads several studies into one matrix on their shared features.
* `NeighborAgreement()` gives the share of neighbouring cells that have the same label.
* `TissueMicrobes()`, `ListSampleValues()`, `SearchInvestigators()` and `LastUpdated()`.
* `InstallAria2c()` installs a pinned `aria2c`.

## Search and metadata

* `SeqoutSearch()` and `SampleSearch()` filter on single-cell evidence and on microbe screening.
* `SeqoutGet()` adds `$sample_table`, `$fastqs`, `$similar` and `$single_cell`.
* Date filters use `published_at`.
* `LongreadProjects(is_single_cell =)` replaces `single_cell =`.

## Counts

* `SeqoutListCounts()` accepts ArrayExpress (`E-MTAB-*`) and DDBJ GEA (`E-GEAD-*`) experiments.
* Features take gene names by default. `gene_names = FALSE` keeps the IDs.
* Each cell gets its sample record by default. `sample_metadata = FALSE` turns this off.
* `genes =` keeps only the named features. `seed =` makes `max_cells` reproducible.
* The client reads `.loom`, `.h5mu`, `.RData`, SingleCellExperiment and Seurat v5 `.rds`, BD Rhapsody and featureCounts tables, and zipped matrix directories.
* SpaceRanger coordinates and images join the cells. `Seqout2Seurat()` makes a `"Spatial"` assay.
* `SeqoutFragments(download = TRUE)` builds a missing `.tbi` index with Rsamtools, and adds `cells`, the deposited per-cell table of each file. `fragments = TRUE` attaches the files to a Seurat or SingleCellExperiment object.

## Downloads

* Downloads use `aria2c` or `axel` when one is on the `PATH`. `SEQOUT_DOWNLOADER` selects the tool.
* A download continues from a partial file, and the client verifies checksums.

# seqout 0.2.8

* Initial CRAN submission.
