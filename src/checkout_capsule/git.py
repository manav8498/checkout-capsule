"""Local Git operations and committed checkout inventory."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


class CapsuleError(Exception):
    """An error that can be reported without a traceback."""


def git(
    path: Path,
    *args: str,
    data: bytes | None = None,
    missing_ok: bool = False,
    source_config: bool = False,
) -> bytes | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "GIT_LFS_"))}
    env.update(
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ATTR_NOSYSTEM="1",
        GIT_LFS_SKIP_SMUDGE="1",
        LC_ALL="C",
    )
    if source_config:
        for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"):
            if name in os.environ:
                env[name] = os.environ[name]
    else:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    command = [
        "git", "-C", str(path),
        "-c", f"core.attributesFile={os.devnull}",
        "-c", "core.protectHFS=true",
        "-c", "core.protectNTFS=true",
        "-c", "core.autocrlf=false",
        "-c", "core.fsmonitor=false",
        "-c", "submodule.recurse=false",
        "-c", "gc.auto=0",
        *args,
    ]
    try:
        result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    except FileNotFoundError as error:
        raise CapsuleError("Git 2.42 or newer is required and must be on PATH") from error
    if result.returncode == 0:
        return result.stdout
    if missing_ok:
        return None
    detail = result.stderr.decode(errors="replace").strip() or f"exit status {result.returncode}"
    raise CapsuleError(f"git {args[0]} failed in {str(path)!r}: {detail}")


def output_path(output: bytes) -> Path:
    return Path(os.fsdecode(output.removesuffix(b"\n")))


def relative_parts(path: str) -> list[str]:
    parts = path.split("/")
    if (
        "\\" in path or ":" in path or any(ord(char) < 32 or ord(char) == 127 for char in path)
        or any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts)
    ):
        raise CapsuleError(f"unsupported submodule path or name {path!r}")
    return parts


@dataclass(frozen=True)
class Source:
    path: Path
    objects: Path
    common_dir: Path
    object_format: str
    bare: bool
    git_dir: Path | None = None

    def run(self, *args: str, **kwargs) -> bytes | None:
        if self.git_dir is not None:
            args = (f"--git-dir={self.git_dir}", *args)
        return git(self.path, *args, **kwargs)

    @classmethod
    def open(cls, path: Path, git_dir: Path | None = None) -> Source | None:
        if not path.is_dir():
            return None
        prefix = (f"--git-dir={git_dir}",) if git_dir is not None else ()
        bare = git(path, *prefix, "rev-parse", "--is-bare-repository", missing_ok=True)
        if bare is None:
            return None
        if git_dir is None and bare == b"false\n":
            root = git(path, "rev-parse", "--show-toplevel", missing_ok=True)
            if root is None or output_path(root).resolve() != path.resolve():
                return None
        return cls(
            path,
            output_path(git(path, *prefix, "rev-parse", "--path-format=absolute", "--git-path", "objects")).resolve(),
            output_path(git(path, *prefix, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve(),
            git(path, *prefix, "rev-parse", "--show-object-format").strip().decode("ascii"),
            bare == b"true\n",
            git_dir,
        )

    def child(self, link: Link, location: str) -> Source:
        candidate = self.path.joinpath(*relative_parts(link.path))
        if not self.bare and self.git_dir is None and candidate.resolve() == candidate:
            child = Source.open(candidate)
            if child and child.run("cat-file", "-t", link.commit, missing_ok=True) == b"commit\n":
                return child

        modules = self.common_dir / "modules"
        cached = modules.joinpath(*relative_parts(link.name))
        if cached.is_dir() and cached.resolve().is_relative_to(modules.resolve()):
            child = Source.open(self.path, cached)
            if child and child.run("cat-file", "-t", link.commit, missing_ok=True) == b"commit\n":
                return child
        raise CapsuleError(
            f"submodule {location!r} is missing pinned commit {link.commit}. "
            "Initialize submodules recursively in a checkout of the selected commit and retry."
        )

    def lfs_media_dirs(self) -> list[Path]:
        # Git LFS resolves relative storage paths against the common Git directory.
        setting = self.run("config", "--get", "lfs.storage", missing_ok=True, source_config=True)
        storage = output_path(setting) if setting and setting != b"\n" else Path("lfs")
        stores = [self.common_dir / storage / "objects"]
        alternates = self.objects / "info/alternates"
        if alternates.is_file():
            for line in alternates.read_bytes().split(b"\n"):
                if line.startswith(b"/"):
                    stores.append(Path(os.fsdecode(line)).parent / "lfs/objects")
        return stores


@dataclass(frozen=True)
class Link:
    path: str
    commit: str
    name: str


@dataclass(frozen=True)
class Asset:
    path: bytes
    oid: str
    size: int


@dataclass(frozen=True)
class Snapshot:
    paths: list[bytes]
    links: list[Link]
    assets: list[Asset]


POINTER_VERSIONS = {
    b"version https://git-lfs.github.com/spec/v1",
    b"version https://hawser.github.com/spec/v1",
    b"version http://git-media.io/v/2",
}


def read_snapshot(repo: Path, commit: str) -> Snapshot:
    paths = []
    regular = {}
    gitlinks = {}
    has_gitmodules = False
    tree = git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)
    for entry in tree.split(b"\0")[:-1]:
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        paths.append(name)
        if kind == b"commit":
            gitlinks[name] = oid.decode("ascii")
        elif mode in (b"100644", b"100755"):
            regular[name] = oid
            if name == b".gitmodules":
                has_gitmodules = True

    links = []
    if gitlinks:
        if not has_gitmodules:
            raise CapsuleError(f"commit {commit} has submodules without a regular .gitmodules file")
        declarations = git(
            repo, "config", "--no-includes", "--blob", f"{commit}:.gitmodules",
            "--null", "--list",
        )
        submodules = {}
        for record in declarations.split(b"\0")[:-1]:
            key, separator, value = record.partition(b"\n")
            if not (separator and key.startswith(b"submodule.") and key.endswith(b".path")):
                continue
            if value in gitlinks:
                if value in submodules:
                    raise CapsuleError(f"duplicate .gitmodules declaration for {os.fsdecode(value)!r}")
                try:
                    name = key[len(b"submodule."):-len(b".path")].decode("utf-8")
                    path = value.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise CapsuleError("submodule names and paths must be UTF-8") from error
                relative_parts(name)
                relative_parts(path)
                submodules[value] = (path, name)
        seen_names = set()
        for raw_path, pin in gitlinks.items():
            if raw_path not in submodules:
                raise CapsuleError(f"unmapped gitlink {os.fsdecode(raw_path)!r} in {commit}")
            path, name = submodules[raw_path]
            if name in seen_names:
                raise CapsuleError(f"submodule name {name!r} maps to multiple gitlinks")
            seen_names.add(name)
            links.append(Link(path, pin, name))

    assets = []
    if regular:
        attr = git(
            repo, "check-attr", f"--source={commit}", "--stdin", "-z", "filter",
            data=b"\0".join(regular) + b"\0",
        ).split(b"\0")[:-1]
        lfs_paths = [path for path, _, value in zip(attr[::3], attr[1::3], attr[2::3]) if value == b"lfs"]
        if lfs_paths:
            contents = read_small_blobs(repo, sorted({regular[path] for path in lfs_paths}))
            for path in lfs_paths:
                body = contents.get(regular[path])
                if body is None:
                    continue
                lines = [line for line in body.strip().splitlines() if line]
                if not lines or lines[0] not in POINTER_VERSIONS:
                    continue
                if any(line.startswith(b"ext-") for line in lines[1:]):
                    raise CapsuleError(f"LFS pointer extensions are unsupported at {os.fsdecode(path)!r}")
                match = re.fullmatch(rb"oid sha256:([0-9a-f]{64})\nsize ([+]?[0-9]+|-0+)", b"\n".join(lines[1:]))
                if not match or not 0 <= int(match[2]) < 2**63:
                    raise CapsuleError(f"invalid LFS pointer at {os.fsdecode(path)!r}")
                assets.append(Asset(path, match[1].decode("ascii"), int(match[2])))
    return Snapshot(paths, links, assets)


def read_small_blobs(repo: Path, oids: list[bytes]) -> dict[bytes, bytes]:
    input_data = b"\n".join(oids) + b"\n"
    info = git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)", data=input_data)
    small = []
    for line in info.splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[1] != b"blob":
            raise CapsuleError(f"missing Git blob {line.decode('ascii', errors='replace')!r}")
        if int(fields[2]) < 1024:
            small.append(fields[0])
    if not small:
        return {}
    raw = git(repo, "cat-file", "--batch", data=b"\n".join(small) + b"\n")
    offset = 0
    contents = {}
    for oid in small:
        end = raw.index(b"\n", offset)
        reported, kind, size = raw[offset:end].split()
        if reported != oid or kind != b"blob":
            raise CapsuleError("Git returned unexpected LFS pointer inventory")
        offset = end + 1
        length = int(size)
        contents[oid] = raw[offset:offset + length]
        offset += length + 1
    return contents


def object_path(oid: str) -> Path:
    return Path(oid[:2], oid[2:4], oid)
