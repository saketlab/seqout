---
description: "Seven runnable notebooks: search, datasets, accessions, offline Parquet queries, counts, ontology matches, and collections and sample cohorts."
---

# Examples

Each Jupyter notebook shows one part of the `seqout` library:

* [Get started](01_getting_started.md): connect, search with filters and facets, look up authors and citations, and load a dataset.
* [Explore a dataset](02_working_with_a_dataset.md): query study designs, samples, experiments, runs, alignments, publications, and read-derived quality metrics.
* [Accessions and archives](03_accessions_and_archives.md): classify and map accessions across archives, and inspect cross-references.
* [Offline with Parquet](04_offline_with_parquet.md): list tables and query a local or remote dump with SQL and DuckDB.
* [Counts and metadata](05_counts_and_metadata.md): parse single-cell, multimodal, spatial, ATAC, and bulk supplementary files into AnnData objects.
* [Ontologies](06_ontology.md): look up terms, control synonym expansion in search, search terms with typos, and harmonise free-text cell-type labels to ontology IDs.
* [Collections and cohorts](07_collections_and_cohorts.md): browse the single-cell, spatial, perturbation, long-read, country, tissue, and disease collections, and build cross-study sample cohorts with `sample_search()`.

For the terminal, see [Command-line examples](command-line.md).
