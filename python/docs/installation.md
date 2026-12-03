---
description: "Install the seqout Python library and CLI tool with uv, pipx or pip. Requires Python 3.13 or newer."
---

# Installation

## Install as a command-line tool


### Using `uv`

```bash
uv tool install seqout
```

### Using `pipx`

```bash
pipx install seqout
```

## Install as a library

Add `seqout` as a dependency of your Python project:

### Using `uv`

```bash
uv add seqout
```

### Using `pip`

```bash
pip install seqout
```

To get the development version, install from GitHub:

```bash
uv add "git+https://github.com/saketlab/seqout.git#subdirectory=python"
```

### Optional components

To read processed counts matrices, `seqout` needs four optional dependencies: `anndata`, `h5py`, `scipy`, and `rdata`. The `counts` extra installs them:

```bash
uv add "seqout[counts]"
```
The [`SeqoutListCounts`](reference/counts.md) class uses them to read the count matrices of an accession into AnnData.

The extra needs `anndata` 0.13 or later, which can write the text columns of pandas 3 to an `.h5ad` file.

To save a table as `.xlsx`, install the `excel` extra:

```bash
uv add "seqout[excel]"
```

To index ATAC fragments files after `fragments(download=True)`, install the `atac` extra. It adds `pysam`. `pysam` has no Windows build:

```bash
uv add "seqout[atac]"
```
