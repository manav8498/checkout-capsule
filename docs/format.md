# Capsule format v1

A capsule is a ZIP64-compatible ZIP archive with stored members. The Git bundles already contain compressed Git packs. The outer archive keeps LFS bytes as-is and supports standard ZIP readers.

- `manifest.json` records the format string `checkout-capsule/v1`, the ordered `repositories` array and the `assets` object. The root is entry zero. Other entries identify an earlier parent by index and give a path relative to that parent's checkout.
- `git/N.bundle` contains one native Git bundle with `refs/heads/capsule` pointing to entry `N`'s exact commit. The manifest records the Git object format, bundle checksum and byte size, and the LFS object IDs used at that commit.
- `lfs/<oid>` holds a payload keyed by its full SHA-256 object ID. The manifest maps each ID to its byte size. A capsule stores each distinct payload once.

Verification imports the bundles into fresh Git directories, checks Git object integrity, and derives submodule pins and LFS references again from the committed tree. It validates the resulting checkout and hashes hydrated LFS files. The archive's path namespace is fixed by the format. Only Git creates worktree paths from committed trees.

## Recover the root history using Git alone

```sh
unzip -p project.capsule git/0.bundle > root.bundle
git clone --branch capsule root.bundle recovered-root
```

For the full recursive checkout with hydrated assets, use `checkout-capsule unpack`.
