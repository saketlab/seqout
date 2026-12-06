---
description: Every public seqout function and class, grouped by topic.
---

# Reference

Every public function and class, grouped by what it is for. Each entry links to
its full signature, arguments, and return type.

## Connecting

| | |
| --- | --- |
| [`connect()`](client.md#seqout.seqout.connect) | Open a client against the API or the Parquet backend |
| [`connect_to_seqout()`](client.md#seqout.seqout.connect_to_seqout) | The same function under its longer name |
| [`SeqoutAPIClient`](client.md#seqout.clients.api.SeqoutAPIClient) | The API client |
| [`SeqoutParquetClient`](client.md#seqout.clients.parquet.SeqoutParquetClient) | The Parquet client |

## Datasets

| | |
| --- | --- |
| [`Dataset`](dataset.md#seqout.dataset.Dataset) | An accession and everything seqout knows about it |
| [`Dataset.meta`](dataset.md#seqout.dataset.Dataset) | The project record |
| [`Dataset.samples`](dataset.md#seqout.dataset.Dataset) | One record per sample |
| [`Dataset.experiments`](dataset.md#seqout.dataset.Dataset) | One record per library preparation |
| [`Dataset.runs`](dataset.md#seqout.dataset.Dataset) | Every sequencing run, with its file URLs |
| [`Dataset.fastqs`](dataset.md#seqout.dataset.Dataset) | One record per FASTQ file of the runs: URL, name, size, md5 |
| [`Dataset.bams`](dataset.md#seqout.dataset.Dataset) | Submitter-deposited alignment files (BAM/CRAM) |
| [`Dataset.pubs`](dataset.md#seqout.dataset.Dataset) | The publications linked to the dataset |
| [`Dataset.links`](dataset.md#seqout.dataset.Dataset) | The same data in other archives |
| [`Dataset.enriched`](dataset.md#seqout.dataset.Dataset) | Structured per-sample labels |
| [`Dataset.similar`](dataset.md#seqout.dataset.Dataset) | Nearest-neighbour studies in embedding space |
| [`Dataset.single_cell`](dataset.md#seqout.dataset.Dataset) | Per-sample Pentimento metrics, sex/species calls, and microbial flags |
| [`Dataset.sample_table`](dataset.md#seqout.dataset.Dataset) | Submitted, enriched and Pentimento fields joined: one row per sample |
| [`Dataset.detail`](dataset.md#seqout.dataset.Dataset) | The record itself, for a sample or run accession |

## Searching

| | |
| --- | --- |
| [`SearchParams`](search.md#seqout.models.api_models.SearchParams) | A reusable filter set |
| [`SearchResults`](search.md#seqout.models.api_models.SearchResults) | A list-like container of hits, with subsetting and summaries |
| [`SearchFacetCounts`](search.md#seqout.models.search_models.SearchFacetCounts) | `search_facets()`: per-facet counts over a whole match set |
| [`SearchInvestigators`](search.md#seqout.models.search_models.SearchInvestigators) | `search_investigators()`: investigators ranked behind a query |
| [`EnrichedColumns`](search.md#seqout.models.search_models.EnrichedColumns) | `list_sample_values()`: harmonised sample columns and top values |
| [`SimilarStudies`](dataset.md#seqout.models.api_models.SimilarStudies) | `similar()`: studies closest to an accession in embedding space |
| [`ConvertedAccessions`](dataset.md#seqout.models.api_models.ConvertedAccessions) | `convert()`: batched cross-archive resolution and existence checks |
| [`TissueMicrobeRates`](search.md#seqout.models.pentimento_models.TissueMicrobeRates) | `tissue_microbes()`: corpus-wide microbial detection rates by tissue |
| [`LastUpdated`](dataset.md#seqout.models.api_models.LastUpdated) | `last_updated()`: index freshness timestamps per archive |
| [`microbe_detections()`](search.md#seqout.cohort.microbe_detections) | One row per microbe detection in a `sample_search()` or `single_cell()` result |
| [`BaseContainer`](search.md#seqout.models.models.BaseContainer) | `to_df`, `to_csv`, `to_dict`, on every result container |

## Counts matrices

Needs the `counts` extra.

| | |
| --- | --- |
| [`SeqoutListCounts()`](counts.md#seqout.counts.SeqoutCounts) | A lazy reader for a series or sample. `SeqoutCounts`, `seqout_list_counts` and `seqout_counts` are the same object |
| [`CountMatrix`](counts.md#seqout.counts_model.CountMatrix) | A matrix in AnnData orientation, with its annotation |
| [`bind_counts()`](counts.md#seqout.counts.bind_counts) | Concatenate matrices on shared or union features |
| [`pool_counts()`](counts.md#seqout.counts.pool_counts) | Read several studies into one AnnData, with the study in `obs["dataset"]` |
| [`quick_annotation()`](counts.md#seqout.annotate.quick_annotation) | Label cell clusters from marker-gene sets |
| [`neighbor_agreement()`](counts.md#seqout.annotate.neighbor_agreement) | Share of neighbouring cells with the same label, across batches |
| [`SuppFile`](counts.md#seqout.counts_model.SuppFile) | One supplementary file, before download |
| [`Unit`](counts.md#seqout.counts_model.Unit) | A group of files that read as one matrix |
| [`file_role()`](counts.md#seqout.counts_names.file_role) | What a supplementary file is, from its name |
| [`group_key()`](counts.md#seqout.counts_names.group_key) | The key files of one 10x unit share |
| [`is_filtered()`](counts.md#seqout.counts_names.is_filtered) | Whether a name is CellRanger filtered output |

## Utilities

| | |
| --- | --- |
| [`sample_frame()`](utilities.md#seqout.utils.sample_frame) | Sample characteristics as a DataFrame indexed by accession |
| [`install_aria2c()`](utilities.md#seqout.aria2.install_aria2c) | A static `aria2c`, so downloads open several connections to each file |
| [`country_code_to_name()`](utilities.md#seqout.utils.country_code_to_name) | ISO code to country name |
| [`country_name_to_code()`](utilities.md#seqout.utils.country_name_to_code) | Country name to ISO code |
| [`SeqoutError`](utilities.md#seqout.exception.SeqoutError) | Raised when a lookup cannot be answered |
