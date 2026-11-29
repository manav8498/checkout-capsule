"""Capsule format, capture, and offline checkout."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from .git import Asset, CapsuleError, Source, git, object_path, read_snapshot, relative_parts

FORMAT = "checkout-capsule/v1"
MANIFEST = "manifest.json"
MANIFEST_LIMIT = 16 * 1024 * 1024
OBJECT_ID_LENGTH = {"sha1": 40, "sha256": 64}
CAPSULE_REF = "refs/heads/capsule"
BUFFER_SIZE = 1024 * 1024
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True)
class Repository:
    parent: int | None
    path: str
    commit: str
    object_format: str
    bundle_sha256: str
    bundle_bytes: int
    lfs: list[str]


@dataclass(frozen=True)
class Inventory:
    repositories: list[Repository]
    assets: dict[str, int]

    def to_dict(self) -> dict:
        return {"format": FORMAT, "repositories": [asdict(repo) for repo in self.repositories], "assets": self.assets}

    def locations(self) -> list[str]:
        paths = ["."]
        for repo in self.repositories[1:]:
            parent = paths[repo.parent]
            paths.append(repo.path if parent == "." else f"{parent}/{repo.path}")
        return paths


def bundle_member(index: int) -> str:
    return f"git/{index}.bundle"


def asset_member(oid: str) -> str:
    return f"lfs/{oid}"


def hex_id(value: str, size: int) -> bool:
    return isinstance(value, str) and len(value) == size and re.fullmatch(r"[0-9a-f]+", value) is not None


def size_value(value: int) -> bool:
    return type(value) is int and 0 <= value < 2**63


def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    parsed = {}
    for key, value in pairs:
        if key in parsed:
            raise CapsuleError(f"duplicate manifest key {key!r}")
        parsed[key] = value
    return parsed


def read_inventory(archive: ZipFile) -> Inventory:
    members = {}
    for entry in archive.infolist():
        if entry.filename in members or entry.compress_type != ZIP_STORED or entry.flag_bits & 1 or entry.is_dir():
            raise CapsuleError(f"unsupported or duplicate archive member {entry.filename!r}")
        members[entry.filename] = entry.file_size
    if not 0 < members.get(MANIFEST, 0) <= MANIFEST_LIMIT:
        raise CapsuleError("missing or oversized capsule manifest")

    try:
        manifest = json.loads(archive.read(MANIFEST), object_pairs_hook=reject_duplicate_keys)
        if set(manifest) != {"format", "repositories", "assets"} or manifest["format"] != FORMAT:
            raise CapsuleError("unsupported capsule manifest format")
        repositories = [Repository(**record) for record in manifest["repositories"]]
        assets = manifest["assets"]
        if not isinstance(assets, dict) or not repositories:
            raise CapsuleError("the manifest needs a root repository and an LFS inventory")
        for oid, size in assets.items():
            if not hex_id(oid, 64) or not size_value(size):
                raise CapsuleError("invalid LFS object in manifest")
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        raise CapsuleError("malformed capsule manifest") from error

    expected = {MANIFEST: members[MANIFEST]}
    referenced = set()
    seen = set()
    for index, repo in enumerate(repositories):
        oid_length = OBJECT_ID_LENGTH.get(repo.object_format) if isinstance(repo.object_format, str) else None
        if not (
            oid_length and hex_id(repo.commit, oid_length) and hex_id(repo.bundle_sha256, 64)
            and size_value(repo.bundle_bytes) and repo.bundle_bytes > 0 and isinstance(repo.lfs, list)
            and all(hex_id(oid, 64) and oid in assets for oid in repo.lfs)
            and len(repo.lfs) == len(set(repo.lfs))
        ):
            raise CapsuleError(f"invalid repository entry {index} in manifest")
        if index == 0:
            if repo.parent is not None or repo.path != ".":
                raise CapsuleError("invalid root entry in manifest")
        else:
            if type(repo.parent) is not int or not 0 <= repo.parent < index or not isinstance(repo.path, str):
                raise CapsuleError(f"invalid submodule entry {index} in manifest")
            relative_parts(repo.path)
            key = (repo.parent, repo.path)
            if key in seen:
                raise CapsuleError(f"duplicate submodule path {repo.path!r}")
            seen.add(key)
        referenced.update(repo.lfs)
        expected[bundle_member(index)] = repo.bundle_bytes
    if referenced != set(assets):
        raise CapsuleError("manifest contains unreferenced LFS objects")
    expected.update({asset_member(oid): size for oid, size in assets.items()})
    if members != expected:
        difference = sorted(name for name in members.keys() | expected.keys() if members.get(name) != expected.get(name))
        raise CapsuleError(f"archive members do not match the manifest: {difference[0]!r}")
    return Inventory(repositories, assets)


def copy_and_hash(source: BinaryIO, destination: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(BUFFER_SIZE):
        destination.write(chunk)
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def add_file(archive: ZipFile, member: str, path: Path) -> tuple[str, int]:
    with path.open("rb") as source, archive.open(member, "w", force_zip64=True) as destination:
        return copy_and_hash(source, destination)


def read_file(archive: ZipFile, member: str, path: Path, sha256: str, size: int) -> None:
    with archive.open(member) as source, path.open("xb") as destination:
        actual = copy_and_hash(source, destination)
    if actual != (sha256, size):
        raise CapsuleError(f"integrity check failed for {member!r}")


def restore_directory(source: Path, destination: Path) -> None:
    """Publish a complete checkout without replacing an existing destination."""
    if sys.platform.startswith("linux"):
        operation = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
        if operation is None:
            raise CapsuleError("atomic restore requires renameat2 on Linux")
        result = operation(-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        operation = ctypes.CDLL(None, use_errno=True).renamex_np
        result = operation(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
    else:
        raise CapsuleError("publishing a checkout is supported on Linux and macOS")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), destination)


def require_absent(path: Path) -> None:
    if os.path.lexists(path):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), path)


@dataclass(frozen=True)
class Capture:
    source: Source
    commit: str
    parent: int | None
    path: str
    location: str
    ancestors: frozenset[tuple[Path, str]]


def pack(source_path: Path, ref: str, output: Path) -> Inventory:
    require_absent(output)
    source = Source.open(source_path)
    if not source:
        raise CapsuleError(f"{str(source_path)!r} is not the root of a Git worktree or a bare repository")
    pin = source.run("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}", missing_ok=True)
    if pin is None:
        raise CapsuleError(f"could not resolve {ref!r} to a locally available commit")
    commit = pin.strip().decode("ascii")

    fd, filename = tempfile.mkstemp(prefix=".checkout-capsule-", dir=output.parent)
    os.close(fd)
    workfile = Path(filename)
    try:
        with tempfile.TemporaryDirectory(prefix="checkout-capsule-pack-") as temp:
            with ZipFile(workfile, "w", compression=ZIP_STORED) as archive:
                inventory = capture(archive, Path(temp), source, commit)
        verify(workfile)
        os.link(workfile, output)
    finally:
        workfile.unlink(missing_ok=True)
    return inventory


def capture(archive: ZipFile, scratch: Path, source: Source, commit: str) -> Inventory:
    pending = [Capture(source, commit, None, ".", ".", frozenset())]
    repositories = []
    assets = {}
    cache_candidates = {}
    for index, node in enumerate(pending):
        identity = (node.source.objects, node.commit)
        if identity in node.ancestors:
            raise CapsuleError(f"recursive gitlink cycle at {node.location!r}")
        ancestors = node.ancestors | {identity}
        shadow = scratch / "shadow"
        git(scratch, "init", "--bare", "--quiet", "--template=", f"--object-format={node.source.object_format}", str(shadow))
        try:
            store = node.source.objects
            if b"\n" in os.fsencode(store):
                raise CapsuleError("a Git object store path containing a newline cannot be bundled")
            (shadow / "objects/info/alternates").write_bytes(os.fsencode(store) + b"\n")
            git(shadow, "update-ref", CAPSULE_REF, node.commit)
            snapshot = read_snapshot(shadow, node.commit)
            bundle = scratch / "checkout.bundle"
            try:
                git(shadow, "bundle", "create", "--quiet", str(bundle), CAPSULE_REF)
                digest, size = add_file(archive, bundle_member(index), bundle)
            except CapsuleError as error:
                raise CapsuleError(
                    f"could not capture complete Git history for {node.location!r} at {node.commit}. "
                    f"Use a full local copy of its Git objects. {error}"
                ) from error
            finally:
                bundle.unlink(missing_ok=True)
        finally:
            shutil.rmtree(shadow)

        if snapshot.assets:
            stores = node.source.lfs_media_dirs()
            for item in snapshot.assets:
                previous = assets.setdefault(item.oid, item.size)
                if previous != item.size:
                    raise CapsuleError(f"inconsistent declared size for LFS object {item.oid}")
                candidates = cache_candidates.setdefault(item.oid, {})
                for store in stores:
                    candidates[store / object_path(item.oid)] = f"{node.location}/{os.fsdecode(item.path)}"
        repositories.append(Repository(
            node.parent, node.path, node.commit, node.source.object_format, digest, size,
            sorted({asset.oid for asset in snapshot.assets}),
        ))
        for child in snapshot.links:
            location = child.path if node.location == "." else f"{node.location}/{child.path}"
            child_source = node.source.child(child, location)
            pending.append(Capture(child_source, child.commit, index, child.path, location, ancestors))

    for oid, candidates in sorted(cache_candidates.items()):
        if oid == EMPTY_SHA256 and assets[oid] == 0:
            archive.writestr(asset_member(oid), b"")
            continue
        path = next((candidate for candidate in candidates if candidate.is_file()), None)
        if path is None:
            location = next(iter(candidates.values()))
            raise CapsuleError(
                f"missing LFS object sha256:{oid} for {location!r}. "
                "Run git lfs fetch for the selected commit in that repository and retry."
            )
        if add_file(archive, asset_member(oid), path) != (oid, assets[oid]):
            raise CapsuleError(f"cached LFS object sha256:{oid} is corrupt or changed during capture: {str(path)!r}")

    inventory = Inventory(repositories, assets)
    manifest = (json.dumps(inventory.to_dict(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()
    if len(manifest) > MANIFEST_LIMIT:
        raise CapsuleError("capsule manifest exceeds the format size limit")
    archive.writestr(MANIFEST, manifest)
    return inventory


def inspect(path: Path) -> Inventory:
    with ZipFile(path) as archive:
        return read_inventory(archive)


def verify(path: Path, expected_commit: str | None = None) -> Inventory:
    with tempfile.TemporaryDirectory(prefix="checkout-capsule-verify-") as temp:
        return materialize(path, Path(temp), expected_commit)


def unpack(path: Path, destination: Path, expected_commit: str | None = None) -> Inventory:
    require_absent(destination)
    with tempfile.TemporaryDirectory(prefix=".checkout-capsule-", dir=destination.parent) as temp:
        scratch = Path(temp)
        inventory = materialize(path, scratch, expected_commit)
        restore_directory(scratch / "checkout", destination)
    return inventory


def materialize(path: Path, scratch: Path, expected_commit: str | None) -> Inventory:
    try:
        with ZipFile(path) as archive:
            inventory = read_inventory(archive)
            if expected_commit is not None:
                actual = inventory.repositories[0].commit
                if not hex_id(expected_commit, len(actual)):
                    raise CapsuleError("the expected commit must be a full lowercase Git object ID")
                if actual != expected_commit:
                    raise CapsuleError(f"expected commit {expected_commit}, but the capsule declares {actual}")
            return restore(archive, inventory, scratch)
    except BadZipFile as error:
        raise CapsuleError(f"damaged or invalid capsule: {error}") from error


def assert_checkout_paths(directory: Path, paths: list[bytes]) -> None:
    """Detect silent case or normalization collisions on the destination filesystem."""
    directories = {}
    base = os.fsencode(directory)
    for path in paths:
        parts = path.split(b"/")
        parent = base
        for depth, name in enumerate(parts):
            if parent not in directories:
                with os.scandir(parent) as entries:
                    directories[parent] = {entry.name: entry.is_dir(follow_symlinks=False) for entry in entries}
            contents = directories[parent]
            if name not in contents or (depth < len(parts) - 1 and not contents[name]):
                raise CapsuleError(f"checkout could not represent committed path {os.fsdecode(path)!r}")
            parent = os.path.join(parent, name)


def restore(archive: ZipFile, inventory: Inventory, scratch: Path) -> Inventory:
    assets = scratch / "assets"
    assets.mkdir()
    for oid, size in inventory.assets.items():
        read_file(archive, asset_member(oid), assets / oid, oid, size)

    directories = []
    children = [{} for _ in inventory.repositories]
    for index, node in enumerate(inventory.repositories):
        if node.parent is not None:
            children[node.parent][node.path] = node.commit
    for index, node in enumerate(inventory.repositories):
        directory = scratch / "checkout" if node.parent is None else directories[node.parent].joinpath(*relative_parts(node.path))
        directory.mkdir(parents=False, exist_ok=True)
        if directory.is_symlink() or any(directory.iterdir()):
            raise CapsuleError(f"checkout path is not an empty Git worktree: {str(directory)!r}")
        directories.append(directory)
        git(directory, "init", "--quiet", "--template=", f"--object-format={node.object_format}", "--initial-branch=capsule")
        bundle = scratch / "checkout.bundle"
        read_file(archive, bundle_member(index), bundle, node.bundle_sha256, node.bundle_bytes)
        heads = git(directory, "bundle", "list-heads", str(bundle))
        if heads != f"{node.commit} {CAPSULE_REF}\n".encode("ascii"):
            raise CapsuleError(f"unexpected Git bundle refs in repository {index}")
        git(directory, "bundle", "unbundle", str(bundle))
        bundle.unlink()
        git(directory, "update-ref", CAPSULE_REF, node.commit)
        git(directory, "fsck", "--full", "--no-reflogs", "--no-dangling")
        snapshot = read_snapshot(directory, node.commit)
        if {link.path: link.commit for link in snapshot.links} != children[index]:
            raise CapsuleError(f"manifest does not match committed submodule pins in repository {index}")
        if set(node.lfs) != {item.oid for item in snapshot.assets}:
            raise CapsuleError(f"manifest does not match committed LFS inventory in repository {index}")
        if any(inventory.assets[item.oid] != item.size for item in snapshot.assets):
            raise CapsuleError(f"manifest does not match committed LFS sizes in repository {index}")

        git(directory, "checkout", "--quiet", "--detach", "--no-recurse-submodules", node.commit)
        assert_checkout_paths(directory, snapshot.paths)
        for link in snapshot.links:
            git(directory, "config", "--local", f"submodule.{link.name}.active", "true")
        if snapshot.assets:
            hydrate_lfs(directory, node.lfs, snapshot.assets, assets)
    return inventory


def hydrate_lfs(directory: Path, oids: list[str], snapshot_assets: list[Asset], assets: Path) -> None:
    cache = directory / ".git/lfs/objects"
    for oid in oids:
        cached = cache / object_path(oid)
        cached.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(assets / oid, cached)
    git(directory, "config", "--local", "lfs.storage", "lfs")
    git(directory, "lfs", "install", "--local", "--skip-repo")
    git(directory, "-c", "lfs.fetchinclude=", "-c", "lfs.fetchexclude=", "lfs", "checkout")
    for asset in snapshot_assets:
        path = directory / os.fsdecode(asset.path)
        with path.open("rb") as content:
            local = (hashlib.file_digest(content, "sha256").hexdigest(), os.fstat(content.fileno()).st_size)
        if local != (asset.oid, asset.size):
            raise CapsuleError(f"Git LFS did not hydrate {os.fsdecode(asset.path)!r} to the expected bytes")
