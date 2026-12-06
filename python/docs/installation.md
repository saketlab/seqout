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

To read processed counts matrices, `seqout` needs five optional dependencies: `anndata`, `h5py`, `scipy`, `rdata`, and `isal`. The `counts` extra installs these along with the standard install:

```bash
uv add "seqout[counts]"
```

To save a table as `.xlsx`, install the `excel` extra:

```bash
uv add "seqout[excel]"
```

To index ATAC fragments files after `fragments(download=True)`, install the `atac` extra. It adds `pysam`. `pysam` has no Windows build:

```bash
uv add "seqout[atac]"
```

To download over FTP through a SOCKS5 proxy, install the `socks` extra and set `SEQOUT_SOCKS_PROXY=host:port`. The extra adds `pysocks`:

```bash
uv add "seqout[socks]"
```
