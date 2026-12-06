---
description: "The seqout Python library: metadata, search with filters, counts matrices, and file downloads."
---

# Python library

The `seqout` python library can load study metadata from a study, sample, experiment, or run accession, search for studies, and build sample cohorts across studies. It can also map free-text labels to ontology terms and read processed counts matrices into `AnnData`. 

For the full signature of each method, see the [Reference](reference/index.md).

## Connect to a backend

The `connect()` method returns a client object. The `backend` argument is used for selecting the backend:

```python
from seqout import connect

# Connect to the REST API backend (default)
sq = connect()

# Connect to the Parquet backend using DuckDB
pq = connect(backend="parquet")
```

The `connect()` method can also be optionally used as a context manager.

```python
from seqout import connect

with connect() as sq:
    results = sq.search("lung cancer", db="geo")
```

## Retrieve study datasets

The `get()` method takes as input a study, experiment, sample, run, or BioSample accession and returns a `Dataset` object, with the linked records from the other archives resolved.

```python
with connect() as sq:
    dataset = sq.get("GSE168652")

    dataset.meta          # Study-level metadata
    dataset.samples       # Per-sample metadata records
    dataset.experiments   # Library preparation metadata
    dataset.runs          # Sequencing run details and URLs
    dataset.pubs          # Associated publication records
    dataset.links         # Resolved accession mappings in other archives
    dataset.enriched      # Harmonised cell-level and sample-level metadata
    dataset.similar       # Nearest-neighbour studies in embedding space
    dataset.single_cell   # Per-sample Pentimento metrics and microbial flags
    dataset.fastqs        # One row for each FASTQ file, with its URL, size and checksum
    dataset.sample_table  # samples, enriched and single_cell joined on the sample
```

`kind` and the parent accessions are given as plain attributes:

```python
dataset.kind      # Accession classification (e.g., series, study, sample, run)
dataset.project   # Mapped study or series accession
dataset.sra       # Parent SRA study accession
dataset.geo       # Parent GEO series accession
```

For a run, sample, or experiment accession, `detail` holds the attributes of that record:

```python
# Query detailed run metadata
run_detail = sq.get("SRR13927092").detail

# Query detailed sample metadata
sample_detail = sq.get("GSM5155196").detail
```

## Search for studies

The `search()` method can take a text query, metadata filters, or both:

```python
with connect() as sq:
    results = sq.search("lung cancer", db="geo", organism="Homo sapiens")
    for r in results:
        print(r.accession, r.title, r.citation_count)
```

`search()` also accepts a `SearchParams` object:

```python
from seqout import SearchParams

params = SearchParams(q="lung cancer", db="geo", organism="Homo sapiens")
results = sq.search(params)
```

By default, `search()` reads every page and returns every match. Set `limit` to cap the number of records:

```python
# Retrieve all matches
results_all = sq.search("lung cancer", db="geo")

# Retrieve a maximum of 25 matches
results_limited = sq.search("lung cancer", db="geo", limit=25)
```

### Search filters

Filters are keyword arguments:

| Argument | Effect |
|---|---|
| `db` or `source` | Limits the search to one archive, such as `geo` or `sra`. |
| `organism` | Filters by scientific name, such as `Homo sapiens`. |
| `library_strategy`, `library_source`, `platform`, `instrument_model` | Filter by library and sequencer. |
| `assay_l1`, `assay_l2` | Filter by assay class and by assay. |
| `country`, `geo_country`, `geo_country_code`, `geo_country_code_iso2`, `geo_state`, `geo_district`, `geo_city`, `geo_postcode`, `geo_lat`, `geo_lng`, `geo_radius_km` | Filter by location. |
| `journal` | Filters by journal. |
| `multi_platform` | `True` keeps studies that used more than one platform. |
| `long_read` | `True` keeps studies with a PacBio or Oxford Nanopore experiment. |
| `date_from`, `date_to` | Filter by the release date of the study (`published_at`), as `yyyy-mm-dd`. |
| `published_after`, `published_before` | Filter by the same release date, on the `search/structured` index. |
| `pub_date_after`, `pub_date_before` | Filter by the publication date of the linked paper. |
| `sample_tissue`, `sample_disease`, `sample_cell_type` | Keep studies with at least one sample that has the value. |
| `single_cell` | `True` keeps the studies that seqout classifies as single-cell. |
| `microbes` | `"found"` keeps screened studies with a detection. `"none"` keeps screened studies with no detection. |

The `microbes` filter costs one request per result. It stops after 200 results and warns if more remain.

> `library_source` does not combine with `assay_l1`, `assay_l2`, or any `geo_*` filter. 

### Structured searches

A query becomes a structured search when it contains uppercase logical operators (`AND`, `OR`, `NOT`), parentheses `()`, or a `*` wildcard at the end of a word:

```python
results = sq.search('("aging" OR "aged") (gut OR colon) immun*')
```

A structured search matches the terms verbatim, with no synonyms and no spelling correction. `structured=True` gives the same behaviour to a query without operators:

```python
# Standard search with synonym expansion
sq.search("liver cancer")

# Exact term search
sq.search("liver cancer", structured=True)
```

### Term expansion

Seqout's search by default widens every query with synonyms from eight ontologies: `MONDO`, `MeSH`, `HGNC`, `CHEBI`, `UBERON`, `CL`, `EFO`, and `CVCL`. 

Two arguments can control this behaviour. The `expand=False` flag turns expansion off. To exclude individual ontologies, the `exclude_ontology` flag can be used.

```python
# The words as typed; same request as structured=True
sq.search("spinal muscular atrophy", expand=False)

# Expansion on, but without these two sources
sq.search("spinal muscular atrophy", exclude_ontology=["MeSH", "CVCL"])
```

### Case-sensitive search

With `case_sensitive=True`, a study matches only if its title or summary contains each query word whole and in the same case:

```python
sq.search("LINE", case_sensitive=True)
```

Operators and a trailing `*` still work. Spelling correction is switched off for case sensitive searches.

### Search in natural language

The `search_nl()` method accepts a plain English sentence.  The result's `.parsed` attribute shows how the query sentence was parsed.

```python
with connect() as sq:
    hits = sq.search_nl("human PBMC 10x from 2023", limit=5)
    hits.parsed["filters"]  # {'organism': ['Homo sapiens'], 'year_from': 2023}
    hits.parsed["q"]        # 'pbmc 10x'

    # parse only, no search
    sq.search_nl("mouse liver ATAC after 2022", dry_run=True).parsed
```

> Negations such as "excluding mouse" cannot be used. The `search_nl()` method also stops at one page of 200 rows. For more results, pass the parsed filters to the `search()` method instead.

### Sort search results

Search results can be sorted by `"citations"`, `"journal"`, or `"year"`,  in either `"desc"` or `"asc"` order.

```python
results = sq.search("hepatocellular carcinoma", sortby="citations", order="desc")
```

### Count matches by facet

The `search_facets()` method breaks down every match of a query by organism, country, library strategy, library source, instrument, platform, and journal. 

The `search_suggest()` method returns spelling corrections for a query without any results.

```python
f = sq.search_facets("liver cancer", organism="Homo sapiens")
f.total
f.to_df().query("facet == 'library_strategy'")

sq.search_suggest("livre cancr")[0].corrected_query  # "liver cancer"
```

### List filter values

Filters match exact values. The `list_*` methods return the accepted values, each with a count. `list_centers()` is the exception: `center` is not a search filter. Filter the results on their `center_name` field instead.

| Method | Returns |
|---|---|
| `list_organisms(common_names=False)` | Organisms. |
| `list_assays(country=None)` | Both assay levels, in a `level` column. |
| `list_platforms()` | Platforms, with counts per archive. |
| `list_library_strategies()` | Library strategies. |
| `list_instrument_models()` | Instrument models. |
| `list_journals(limit=500)` | Journals. `limit` accepts 1 to 5000. |
| `list_centers(limit=500)` | Submitting centres. `limit` accepts 1 to 5000. |
| `list_sample_values(column=None, limit=50)` | The 17 harmonised sample columns of `sample_search()` and their top values. |

### Other search methods

| Method | Returns |
|---|---|
| `search_investigators()` | Senior authors (or all authors) of the studies that match a query, ranked. |
| `similar()` | Nearest-neighbour studies in embedding space. |
| `convert()` | Linked accessions in other archives, for a batch of accessions. |
| `tissue_microbes()` | Microbial detection rates by tissue, across the whole corpus. |
| `last_updated()` | The last update time of each archive. |


## Explore ontology mappings

To see the synonyms and identifiers Seqout's ontology graph holds for a term, call `ontology()`:

```python
term = sq.ontology("liver")

print(term.xrefs)          # Ontology CURIEs (e.g., UBERON:0002107)
print(term.sources)        # Source ontologies (e.g., UBERON, MeSH)
print(term.synonyms)       # Synonyms the search matched
print(term.children)       # Child terms in the ontology hierarchy

# Identifiers of a term and of the terms below it
sq.ontology_descendants("plasma cell", depth=1, ontology="CL")
```

`max_hops` (1 to 4, default 2) sets how many edges the synonym search follows. To skip the child-term lookup, pass `children=False`:

```python
sq.ontology("breast cancer", children=False)
```

### Map a metadata column to ontology identifiers

To add ontology identifiers to a column of free-text labels such as `"T cell"`, `"hepatocyte"`, or `"HeLa"`, call `map_to_ontology()`. It writes the CURIEs of each label to a new `<column>_ontology_id` column:

```python
meta = pd.DataFrame({"celltype": ["T cell", "hepatocyte", "HeLa"]})

sq.map_to_ontology(meta, "celltype")
#      celltype         celltype_ontology_id
# 0      T cell      CL:0000084,MeSH:D013601
# 1  hepatocyte      CL:0000182,MeSH:D022781
# 2        HeLa        CVCL_0030,EFO:0001185

# Cell Ontology identifiers only, for several columns
sq.map_to_ontology(meta, ["celltype", "tissue"], ontology="CL")

# Borrow identifiers from a synonym when a label has none
sq.map_to_ontology(meta, "celltype", use_synonyms=True)
```

Unknown labels and empty cells become NA. By default, a label gets only its own identifiers. With `use_synonyms=True`, a label without identifiers borrows them from a synonym within `max_hops` edges (default 1). A synonym can be narrower than the label: `"t cell"` links to `"immature t cell"`.

Each distinct label costs one request.

### Match deposited labels to an ontology

To map cell-type labels the graph does not contain, such as `"CD14 Mono"`, `"CD4 TCM"`, or `"12_B cells"`, call `match_ontology()`. It tries three steps for each label:

1. Look up the label as written.
2. Rewrite the label toward the ontology's wording and look it up again.
3. Search for the label by name.

The `match` column records the step that succeeded:

```python
sq.match_ontology(
    ["CD14 Mono", "CD4 TCM", "B cells", "Memory CD8 T GZMB+", "Doublet"], ontology="CL"
)
#                 label                      query          id                                            name       match  score
# 0           CD14 Mono              cd14 monocyte  CL:0001054                          cd14 positive monocyte       fuzzy    1.0
# 1             CD4 TCM  cd4 central memory t cell  CL:0000904  central cd4 positive, alpha beta memory t cell       fuzzy    1.0
# 2             B cells                     b cell  CL:0000236                                          b cell  normalised    1.0
# 3  Memory CD8 T GZMB+     memory cd8 t gzmb cell  CL:0000909          cd8 positive, alpha beta memory t cell     partial    0.8
# 4             Doublet               doublet cell         NaN                                             NaN         NaN    NaN
```

| `match` | Meaning |
|---|---|
| `"exact"` | The graph contains the label as written. |
| `"normalised"` | The graph contains the rewritten label. |
| `"fuzzy"` | The name search ranked this term closest. |
| `"partial"` | The match ignores words with no ontology term, such as `GZMB` above. |

`score` is the fraction of words the label and the term share. A close name can still be the wrong cell type, so review the `"fuzzy"` and `"partial"` rows.

Always set `ontology`. Without it, a gene symbol can claim a label: HGNC maps `"HSPC"` to a heat shock protein.

A few hundred labels take several minutes. Each label costs at least three requests, and the API allows 100 per minute.

To run only the name search, call `search_ontology("plasmacytoid dendritc", ontology="CL")`.

## Find studies by publications and authors

To find studies from a publication or a person, call `paper()` or `author()`. To look up known accessions, call `classify()`, `summaries()`, or `citations()`:

```python
with connect() as sq:
    # Datasets linked to a PMID
    pub_datasets = sq.paper(pmid="34764296")

    # Datasets linked to an author
    author_datasets = sq.author("Aviv Regev")

    # Accession type
    classification = sq.classify("GSE168652")

    # Short summaries of several projects
    summaries = sq.summaries(["GSE168652", "GSE100379"])

    # BibTeX citations: "original", or "all" to include reanalyses
    bibtex = sq.citations("GSE151530", type="original")
```

## Browse corpus-wide collections

A collection is a curated set of studies, such as all spatial studies. Each collection has three methods: `*_summary` for corpus totals, `*_facets` for the values its filters accept, and `*_projects` for the studies. Pass `limit=None` to read every page:

```python
with connect() as sq:
    # Single-cell studies with genetic or chemical perturbation evidence
    sq.perturbation_summary()
    sq.perturbation_projects(min_confidence="medium", data_availability="both")

    # Spatial transcriptomics studies on a named platform
    sq.spatial_projects(platform="Xenium", organism="Homo sapiens")

    # Single-cell studies from any archive
    sq.singlecell_projects(chemistry="10x 3' v3", organism="Homo sapiens")

    # PacBio and Oxford Nanopore studies
    sq.longread_projects(technology="Oxford Nanopore")

    # Studies submitted from one country (alpha-2, alpha-3, or name)
    sq.country_projects("IN", organism="Homo sapiens")
    sq.country_projects("India", organism="Homo sapiens")

    # Free-text UBERON tissue or MONDO disease terms
    sq.tissue_projects("liver")
    sq.disease_projects("rare", organism="Homo sapiens")  # or a MONDO term
```

## Build sample cohorts

To collect samples across all studies, call `sample_search()` with at least one filter:

```python
with connect() as sq:
    cohort = sq.sample_search(
        organism="Homo sapiens", sex="female", tissue="liver", age_min_years=50
    )
    print(f"Matches found: {cohort.total}")
```

Filters accept ontology CURIEs. A filter also matches samples annotated with a descendant term. To match the term alone, pass `include_descendants=False`:

```python
sq.sample_search(disease_ontology_id="MONDO:0005061", include_descendants=False)
```

To find samples whose reads contain a microbe, pass `microbe`:

```python
# Liver samples with hepatitis B virus reads
hbv_samples = sq.sample_search(tissue="liver", microbe="HBV")
```

To list the detections in a cohort, call `microbe_detections()`. It returns one row per sample, organism, and run. `validated_only=True` keeps only detections that passed viral or bacterial validation:

```python
from seqout import microbe_detections

microbe_detections(hbv_samples, validated_only=True)
```

`microbe_tier` (`"any"`, `"low_breadth"`, or `"high_breadth"`) narrows the detections that count. `microbe_exclude_background=True` drops reagent and skin background organisms.

`single_cell` sets how a sample qualifies as single-cell:

| Value | Rule |
|---|---|
| `"flag"` | Reads `assay_is_single_cell`. Most samples leave this field empty and are dropped. Same as `single_cell_only=True`. |
| `"assay"` | Reads the assay text. |
| `"either"` | Accepts a sample that passes either rule. |

```python
sq.sample_search(tissue="lung", single_cell="either", limit=100)
```

The client applies `"assay"` and `"either"` page by page, so `total` counts samples before this filter. Passing both `single_cell` and `single_cell_only` raises an error.

### Example: CAR-T in acute lymphoblastic leukaemia

`treatment` matches a substring, and submitters spell the therapy "CAR T" or "CAR-T". Each spelling finds different samples, so search both and keep each sample once:

```python
from collections import Counter

spellings = ["CAR T", "CAR-T"]

with connect() as sq:
    {s: sq.sample_search(treatment=s, limit=1).total for s in spellings}

    # each spelling, then each sample once
    cohort = {}
    for s in spellings:
        for row in sq.sample_search(treatment=s, disease_ontology_id="MONDO:0004967"):
            cohort.setdefault(row.sample, row)
```

`MONDO:0004967` is acute lymphoblastic leukaemia, and the search includes its subtypes. To separate cell lines from patient samples, use `sample_type`:

```python
Counter(r.sample_type for r in cohort.values()).most_common()
patients = [r for r in cohort.values() if r.sample_type != "Cell Line"]
```

Some submitters name the CAR antigen in the `treatment` text:

```python
def target(text):
    text = (text or "").lower()
    return "CD19" if "cd19" in text else "CD22" if "cd22" in text else "not stated"

Counter(target(r.treatment) for r in patients).most_common()
```

To find single-cell samples, pass `single_cell_only`. Few flagged samples record a disease, so this query drops the disease filter:

```python
with connect() as sq:
    sc = {}
    for s in spellings:
        for row in sq.sample_search(treatment=s, single_cell_only=True):
            sc.setdefault(row.sample, row)

for r in sorted(sc.values(), key=lambda r: r.cells or 0, reverse=True)[:5]:
    print(r.sample, r.study_accession, r.treatment, r.cells, r.unfiltered)
```

Seqout applies `single_cell_only` itself, so `total` counts flagged samples only. The client logs a warning about the unflagged samples it leaves out.

`cells` is the number of matrix columns. When `unfiltered` is `True`, the columns include every barcode, cell or not.

To open the study behind a row, call `sq.get(row.study_accession)`. To read its matrices, use `SeqoutListCounts`.

## Query read-derived quality metrics

To see what the screen of the raw reads measured, call `single_cell()` or `microbes()`:

```python
with connect() as sq:
    # Single-cell metrics for a study
    sc_metrics = sq.single_cell("GSE168652")
    for sample in sc_metrics:
        print(sample.sample_accession, sample.cells, sample.sex_verdict)
```

`microbes()` lists every microbial detection, including those below the report thresholds:

```python
with connect() as sq:
    detections = sq.microbes("GSM5155196", kind="viral")
    for d in detections:
        print(d.organism, d.n_unitigs, d.max_breadth_frac)
```

Three methods work on whole studies. `single_cell_status()` tells whether a study is single-cell, and on what evidence. `single_cell_summary()` gives the study's totals: cells, runs scanned, and microbes measured. Both return one row, or none if the read screen has no record of the study.

To list every study with single-cell evidence, call `single_cell_studies()`. `data` sets what a study must provide:

| Value | Requirement |
|---|---|
| `"matrix"` | A parsed counts matrix. |
| `"fastq"` | Linked reads. |
| `"both"` | A counts matrix and linked reads. |
| `"any"` | Either. The client logs a warning when the result includes studies with reads only. |

```python
with connect() as sq:
    sq.single_cell_status("GSE168652")[0].kind  # "matrix_and_reads"
    sq.single_cell_summary("GSE168652").to_df()
    sq.single_cell_studies(data="matrix", min_evidence=2, limit=100)
```

## Read counts matrices

To read a study's processed supplementary files into matrices, use `SeqoutListCounts`. It requires the `counts` extra. To list the files without downloading them, call `manifest()`:

```python
from seqout import SeqoutListCounts

counts = SeqoutListCounts("GSE297547")
manifest = counts.manifest()
```

To load one unit, call `matrix()` for a `CountMatrix` with `X`, `obs`, and `var`, or `anndata()` for an `AnnData`. Pass `sample="first"` to take the first preferred unit:

```python
# One sample unit as a CountMatrix (cells by genes)
mat_sample = counts.matrix(sample="GSM8994520")

# The same unit as an AnnData
adata_sample = counts.anndata(sample="GSM8994520")

# Every preferred matrix in the study, concatenated
adata_cohort = counts.anndata()

# Raw feature identifiers as var_names
adata_ids = counts.anndata(sample="GSM8994520", gene_names=False)
```

With `gene_names=True` (the default), features take their names from the `gene_name`, `symbol`, or `gene_names` column of the files, and the original identifier moves to `.var["gene_id"]`. A feature without a name keeps its identifier. `modalities()` and `pool_counts()` accept the same argument.

Multimodal studies arrive in three forms: paired RNA, ADT, and HTO GSM units; 10x Multiome feature classes; or a MuData `.h5mu` file. To read any of them, call `modalities()`. It returns a `{modality: AnnData}` dictionary over the shared cells. To get a container's native object, call `native()`:

```python
mods = counts.modalities(sample="GSM8994520")   # {"rna": AnnData, "adt": AnnData}
raw_obj = counts.native(sample="GSM8994520:rna_C001")
```

### ATAC fragments

To list the fragments files of an ATAC or multiome study, call `fragments()`. Pass `download=True` to also fetch the files and any deposited `.tbi` or `.tbi.gz` index. To attach them to the `AnnData`, call `anndata(fragments=True)`:

```python
frags = SeqoutListCounts("GSE156478").fragments(sample="GSM5065524", download=True)
frags.loc[0, "path"]
```

A download also adds a `cells` column. When the study deposits a per-cell table, each entry holds its rows, indexed by the barcode the fragments file uses:

```python
frags = SeqoutListCounts("GSE184462").fragments(sample="GSM5589382", download=True)
frags.loc[0, "cells"]["cell type"].value_counts()
```

### Spatial samples

When a Visium or SpaceRanger sample deposits `tissue_positions*`, `scalefactors_json.json`, and `tissue_lowres_image.png`, `anndata()` fills `adata.obsm["spatial"]` and `adata.uns["spatial"][library_id]`:

```python
vis = SeqoutListCounts("GSM8881930").anndata()
vis.obsm["spatial"].shape, list(vis.uns["spatial"])
```

### Sample covariates

To get the study's sample-level covariates, indexed by accession, read `design`. It costs no extra request, and `anndata()` copies the same values into `obs`:

```python
counts.design
```

### File-name rules

`SeqoutListCounts` groups supplementary files by name with `file_role()`, `group_key()`, and `is_filtered()`. To classify a file name without downloading anything, call them directly: `file_role("GSM1_barcodes.tsv.gz")` returns `"barcodes"`.

### Filter samples within a study

To pick samples by harmonised metadata before loading any matrix, call `samples()`:

```python
# Liver samples with at least 1000 cells
liver_samples = counts.samples(tissue="liver", min_cell_count=1000)

# The first match as a matrix
adata_liver = counts.matrix(sample=liver_samples["unit"].iloc[0])
```

### Concatenate sample matrices

To join matrices on their shared genes, call `bind_counts()`. `max_cells` caps the cells taken from each matrix, and `seed` makes the subsample reproducible:

```python
from seqout import bind_counts

merged_adata = bind_counts(counts.matrices(), max_cells=1200, seed=0)
```

### Bulk studies

Bulk series use the same methods. Each per-sample count file becomes one observation, so the result is a samples-by-genes `AnnData` with the study's sample characteristics in `obs`:

```python
counts = SeqoutListCounts("GSE135251")   # 216 bulk liver samples, htseq-count output
adata = counts.anndata()                 # (216, 64253)
adata.obs[["group in paper", "fibrosis stage", "nas score"]].head()
```

For a differential expression model, use `counts.design` (see [Sample covariates](#sample-covariates)) as the design table:

```python
from pydeseq2.dds import DeseqDataSet
from pydeseq2.ds import DeseqStats

adata.obs["condition"] = adata.obs["group in paper"].astype(str)
sub = adata[adata.obs["condition"].isin(["control", "NASH_F4"])].copy()
sub = sub[:, sub.X.sum(axis=0) >= 10].copy()   # DESeq2's usual pre-filter

dds = DeseqDataSet(adata=sub, design="~condition")
dds.deseq2()
res = DeseqStats(dds, contrast=["condition", "NASH_F4", "control"])
res.summary()
```

Reading drops the htseq and STAR summary rows (`__no_feature`, `N_unmapped`, and the like), so they never reach the library-size estimate.

### Annotate cell clusters

To label clusters, call `quick_annotation()` with a dictionary that maps each cell type to its marker genes:

```python
from seqout import quick_annotation

markers = {
    "neuron": ["NEUROD2", "TBR1"],
    "microglia": ["CX3CR1", "C1QA"]
}

# One label per cluster
labels = quick_annotation(adata, adata.obs["leiden"], markers)

# One label per cell
adata.obs["celltype"] = labels[adata.obs["leiden"].astype(str)].to_numpy()
```

`labels.attrs["scores"]` holds the raw scores.

## Download supplementary and alignment files

To list a study's processed files, read `dataset.supplementary`. To download them, call `download_project_supplementary_data()`:

```python
from pathlib import Path

with connect() as sq:
    dataset = sq.get("GSE168652")
    files_list = dataset.supplementary

    sq.download_project_supplementary_data(dataset.meta, Path("downloads/"))
```

To list a study's submitted BAM files, read `bams`. To download the openly readable ones, call `download_bams()`. It skips requester-pays files and logs a warning with their count and one example `aws s3 cp` command:

```python
from pathlib import Path

with connect() as sq:
    bams = sq.get("ERP117016").bams
    print(f"Openly readable files: {len(bams.openly_readable)}")

    sq.download_bams("ERP117016", Path("bams/"))
```

## Call API endpoints directly

To fetch a single record type, call the lower-level methods `Dataset` is built on. Each calls one API endpoint:

```python
with connect() as sq:
    meta = sq.fetch_project_metadata("GSE12345")
    samples = sq.fetch_samples("GSE12345")
    experiments = sq.fetch_study_experiments("SRP123456")
    runs = sq.fetch_study_runs("SRP123456", full=True)
    exp_runs = sq.fetch_experiment_runs("SRX10306523")
    study_id = sq.resolve_study("SRR13711483")
```

## Work with the Parquet backend

The Parquet backend shares its method names with the REST API backend. `get()` and the study, experiment, and run lookups work on both. A method with no table in the dump, such as `search()` or `sample_search()`, raises `SeqoutError`. `fetch_samples()` returns archive-specific sample models instead of the API's sample list:

```python
from seqout import connect

with connect(backend="parquet") as pq:
    pq.set_source("https://seqout.org/data")
    dataset = pq.get("GSE169470")
    runs = dataset.runs
```

To list the tables in the dump, call `pq.tables()`. Its `registered` column is `True` only for tables created in the current DuckDB session.

For the setup and limits of the Parquet backend, see [Parquet Backend](parquet.md).

## Output formats and containers

API methods return Pydantic models, and a list of records arrives in a `BaseContainer`. To convert a container, call `to_dict()`, `to_df()`, or `to_csv()`:

```python
runs = sq.fetch_study_runs("SRP123456", full=True)

runs_dict = runs.to_dict()   # list of dictionaries
runs_df = runs.to_df()       # pandas DataFrame
runs.to_csv("runs.csv")      # CSV file
```

## Direct imports

To use the client classes in type hints, import them directly:

```python
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
```
