---
description: "Install the seqout Python library and CLI tool with uv, pipx or pip. Requires Python 3.13 or newer."
---

# Installation

## Install as a command-line tool

`seqout` can be used as a standalone CLI command.

### Using `uv`

```bash
uv tool install seqout
```

### Using `pipx`

```bash
pipx install seqout
```

## Install as a library

`seqout` can be used with any Python project with its library.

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

To read processed counts matrices, `seqout` needs four optional dependencies: `anndata`, `h5py`, `scipy`, and `rdata`. The `counts` extra installs these along with the standard install:

```bash
uv add "seqout[counts]"
```

To save a table as `.xlsx`, install the `excel` extra:

```bash
uv add "seqout[excel]"
```

<!-- Come back to this later -->
To index ATAC fragments files after `fragments(download=True)`, install the `atac` extra. It adds `pysam`. `pysam` has no Windows build:

```bash
uv add "seqout[atac]"
```
