# Checkout Capsule

[![PyPI version](https://img.shields.io/pypi/v/checkout-capsule)](https://pypi.org/project/checkout-capsule/)

**Carry a Git checkout across an air gap in one file.** Checkout Capsule packages a commit, the Git history behind it, every recursively pinned submodule, and the Git LFS bytes used at those pins. It performs a fresh offline checkout before releasing the file.

## Quick install

On macOS or Linux, use Python 3.11+ and Git 2.42+. Install Git LFS 3.x if your checkout uses LFS.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install checkout-capsule
checkout-capsule --version
```

[Download the v0.1.0 wheel for offline installs](https://github.com/manav8498/checkout-capsule/releases/download/v0.1.0/checkout_capsule-0.1.0-py3-none-any.whl) · [Offline install steps](#offline-install) · [Release notes](https://github.com/manav8498/checkout-capsule/releases/tag/v0.1.0)

## Quick start

Pack a prepared local checkout, then move the resulting file to the receiving machine.

```sh
checkout-capsule pack ./project project.capsule
checkout-capsule inspect project.capsule
checkout-capsule verify project.capsule
checkout-capsule unpack project.capsule ./restored-project
```

The restored repository has a detached `HEAD` at the selected commit and a local `capsule` branch pointing to the same commit. Submodule working trees are already initialized at their recorded commits. To bind the restore to a commit ID received through a trusted channel, add `--expect-commit FULL_COMMIT_ID` to `verify` or `unpack`.

From a Checkout Capsule source checkout, run the demo with nested submodules and binary data after installing the CLI and Git LFS.

```sh
python3 examples/demo.py
```

## Prepare a checkout

`pack` reads the selected commit and the data already present on the source machine. Fetch the source dependencies on a connected machine first.

```sh
git clone --recurse-submodules https://example.org/team/project.git
git -C project lfs pull
git -C project submodule foreach --recursive 'git lfs pull'
checkout-capsule pack project project.capsule
```

For another commit or tag, use `--ref REF`. Prepare a local checkout at that pin when its submodules or LFS assets differ from your current checkout. For a shallow source with missing history, fetch the full history in the relevant repository before packing. A missing pin or LFS object is reported with its path and object ID.

## Offline install

Transfer the downloaded wheel with the capsule. On the receiving machine, open a shell in the directory containing the copied wheel.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --no-index ./checkout_capsule-0.1.0-py3-none-any.whl
```

The CLI has zero Python runtime dependencies. The receiving machine needs its own Git and, for LFS capsules, Git LFS binaries.

To build a wheel from source on a connected machine, run the following command. The build may download the build backend.

```sh
python3 -m pip wheel --no-deps --wheel-dir dist .
```

## Why Checkout Capsule

A Git bundle transfers a repository's Git objects. A project that uses submodules and Git LFS can need several more repositories and external blobs before it actually opens. A capsule is designed for teams handing off firmware, games, research code, or other repositories to a machine without access to the original servers. [Why we built it](docs/research.md)

## What the proof covers

| Command | Result |
| --- | --- |
| `pack` | Produces one capsule only after it has passed a scratch restore. |
| `inspect --json` | Shows the recorded commits, dependency tree, and object counts and sizes. Use `verify` for the checkout proof. |
| `verify --json` | Checks checksums and Git object integrity, derives the required pins and LFS objects from the committed tree, and checks out and hashes the hydrated assets. |
| `unpack` | Runs the same checks and then publishes the completed checkout at a new path. |

The transfer scope is one committed Git snapshot, its exact dependency pins, and the Git ancestry reachable from each pin. The completeness guarantee applies to **the selected snapshot**. Older checkouts may require additional LFS objects or different submodule commits. Workspace edits, unrelated refs and tags, reflogs, local credential stores, forge metadata, and build dependencies are outside the capsule format. Standard Git LFS pointers use committed attributes. LFS pointer extensions require an external transformation and are rejected.

Capsules contain repository data in plaintext, including the selected ancestry. Authenticity requires an independently trusted commit ID or a separately authenticated capsule digest. Packing and verification need temporary space for a working checkout, the Git imports, and LFS staging. Publishing uses same-filesystem atomic operations and requires a filesystem that supports them.

## Development

Run `python3 -m pip install .` in an activated virtual environment to install from source.

```sh
python3 -m unittest discover -s tests -v
```

The integration tests use real Git repositories and native LFS objects. See the [format notes](docs/format.md) for recovering ordinary Git bundles with standard tools and the [research notes](docs/research.md) for direct sources and public trials.

MIT licensed.
