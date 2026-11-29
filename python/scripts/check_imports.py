"""
Verify what a given install can import.
"""

import argparse
import importlib
import pkgutil
import sys

# walked, so a new module is checked with no list entry
CORE = ["seqout"] + sorted(
    m.name
    for m in pkgutil.walk_packages(
        importlib.import_module("seqout").__path__, "seqout."
    )
)

OPTIONAL = ["anndata", "h5py", "rdata", "scipy.io", "scipy.sparse"]
ACCELERATORS = ["isal"]


def check(modules: list[str], *, required: bool) -> list[str]:
    failures = []
    for name in modules:
        try:
            importlib.import_module(name)
        except ImportError as e:
            print(f"  {name}: {e}")
            if required:
                failures.append(name)
        else:
            print(f"  {name}: ok")
    return failures


def main() -> int:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", action="store_true", help="no extras installed")
    mode.add_argument("--counts", action="store_true", help="counts extra installed")
    args = ap.parse_args()

    print(f"python {sys.version.split()[0]}")
    print("core modules:")
    failures = check(CORE, required=True)

    if args.base:
        leaked = [m for m in OPTIONAL if m.split(".")[0] in sys.modules]
        if leaked:
            print(f"FAIL: base install imported optional deps: {leaked}")
            return 1
    else:
        print("optional dependencies:")
        failures += check(OPTIONAL, required=args.counts)

    print("accelerators:")
    check(ACCELERATORS, required=False)

    if failures:
        print(f"FAIL: {len(failures)} required import(s) failed")
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
