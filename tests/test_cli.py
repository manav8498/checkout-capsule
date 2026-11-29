"""End-to-end tests using real Git repos, native bundles, and LFS objects."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


class CapsuleCLI(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.temp = Path(workspace.name).resolve()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "GIT_LFS_"))}
        self.env.update(
            PYTHONPATH=str(ROOT / "src"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="Capsule Test",
            GIT_AUTHOR_EMAIL="fixture@example.invalid",
            GIT_COMMITTER_NAME="Capsule Test",
            GIT_COMMITTER_EMAIL="fixture@example.invalid",
        )

    def command(self, *argv, success=True):
        result = subprocess.run(argv, env=self.env, capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def cli(self, *args, success=True):
        return self.command(sys.executable, "-m", "checkout_capsule", *args, success=success)

    def git(self, repo, *args):
        return self.command("git", "-C", repo, *args).stdout.strip()

    def repo(self, name, *flags):
        repo = self.temp / name
        self.git(self.temp, "init", "-q", "--template=", "--initial-branch=main", *flags, repo)
        (repo / "README").write_text(f"{name}\n")
        self.commit(repo, "initial")
        return repo

    def commit(self, repo, message):
        self.git(repo, "add", "--all")
        self.git(repo, "commit", "-qm", message)
        return self.git(repo, "rev-parse", "HEAD")

    def submodule(self, parent, child, path, name):
        self.git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "--name", name, child, path)
        return self.commit(parent, f"add {name}")

    def add_lfs_asset(self, repo, content):
        self.git(repo, "lfs", "install", "--local", "--skip-repo")
        self.git(repo, "lfs", "track", "*.bin")
        (repo / "asset file.bin").write_bytes(content)
        self.commit(repo, "add LFS asset")

    def test_historical_ref_and_dirty_worktree(self):
        source = self.repo("source")
        selected = self.git(source, "rev-parse", "HEAD")
        self.git(source, "tag", "-a", "-m", "Selected snapshot", "selected")
        (source / "README").write_text("later commit\n")
        self.commit(source, "second")
        (source / "README").write_text("dirty\n")
        (source / "secret").write_text("untracked\n")
        (source / "executable").write_text("staged\n")
        self.git(source, "add", "executable")
        before = self.git(source, "status", "--porcelain")
        capsule = self.temp / "snapshot.capsule"

        captured = json.loads(self.cli("pack", source, capsule, "--ref", "selected", "--json").stdout)
        self.assertTrue(captured["verified"])
        self.assertFalse(json.loads(self.cli("inspect", capsule, "--json").stdout)["verified"])
        self.assertEqual(self.git(source, "status", "--porcelain"), before)
        self.assertEqual(captured["repositories"][0]["commit"], selected)

        source.rename(self.temp / "unavailable")
        destination = self.temp / "restored"
        mismatch = self.cli("unpack", capsule, destination, "--expect-commit", "0" * len(selected), success=False)
        self.assertIn("expected commit", mismatch.stderr)
        self.assertFalse(destination.exists())
        self.cli("verify", capsule, "--expect-commit", selected)
        self.cli("unpack", capsule, destination, "--expect-commit", selected)
        self.assertEqual(self.git(destination, "rev-parse", "HEAD"), selected)
        self.assertEqual((destination / "README").read_text(), "source\n")
        self.assertFalse((destination / "secret").exists())
        self.assertFalse((destination / "executable").exists())
        self.assertEqual(self.git(destination, "remote"), "")

    @unittest.skipUnless(shutil.which("git-lfs"), "Git LFS is required for LFS integration")
    def test_nested_detached_pins_custom_lfs_storage_and_deduplication(self):
        leaf = self.repo("leaf")
        inside = self.repo("inside")
        root = self.repo("root")
        content = b"actual binary data\x00\x01" * 500
        self.git(leaf, "config", "lfs.storage", str(self.temp / "custom lfs cache"))
        self.add_lfs_asset(leaf, content)
        target = self.git(leaf, "rev-parse", "HEAD")
        self.submodule(inside, leaf, "two levels/leaf", "module-with-other-name")
        # Submodule clones do not reuse the original cache. Point this checkout at the prepared cache.
        self.git(inside / "two levels/leaf", "config", "lfs.storage", str(self.temp / "custom lfs cache"))
        selected = self.submodule(root, inside, "vendor/inside", "inside")
        self.git(root, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")
        self.git(
            root / "vendor/inside/two levels/leaf", "config", "lfs.storage",
            str(self.temp / "custom lfs cache"),
        )
        self.add_lfs_asset(root, content)
        # The leaf working tree is on a newer commit. Capture must still use the original gitlink.
        leaf_checkout = root / "vendor/inside/two levels/leaf"
        (leaf_checkout / "README").write_text("local leaf commit\n")
        self.commit(leaf_checkout, "local leaf commit")
        capsule = self.temp / "nested.capsule"
        manifest = json.loads(self.cli("pack", root, capsule, "--json").stdout)
        self.assertEqual(len(manifest["repositories"]), 3)
        self.assertEqual(manifest["assets"], {hashlib.sha256(content).hexdigest(): len(content)})
        self.assertNotEqual(manifest["repositories"][0]["commit"], selected)
        self.assertEqual(manifest["repositories"][2]["commit"], target)
        for source in (root, leaf, inside, self.temp / "custom lfs cache"):
            source.rename(self.temp / (source.name + " offline"))

        restored = self.temp / "restored"
        self.cli("unpack", capsule, restored)
        restored_leaf = restored / "vendor/inside/two levels/leaf"
        self.assertEqual((restored / "asset file.bin").read_bytes(), content)
        self.assertEqual((restored_leaf / "asset file.bin").read_bytes(), content)
        self.assertEqual((restored_leaf / "README").read_text(), "leaf\n")
        self.assertEqual(self.git(restored, "status", "--porcelain"), "")
        self.assertEqual(self.git(restored_leaf, "status", "--porcelain"), "")
        status = self.git(restored, "submodule", "status", "--recursive")
        self.assertEqual(len(status.splitlines()), 2)
        self.assertIn(target, status)
        self.assertFalse(any(line.startswith("-") for line in status.splitlines()))

    def test_deinitialized_submodule_uses_cached_repository(self):
        source = self.repo("root")
        child = self.repo("child")
        self.submodule(source, child, "vendor/child", "cached/child")
        self.git(source, "submodule", "deinit", "-f", "--all")
        self.assertFalse((source / "vendor/child/.git").exists())
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", source, capsule)
        destination = self.temp / "restored"
        self.cli("unpack", capsule, destination)
        self.assertEqual((destination / "vendor/child/README").read_text(), "child\n")

    def test_missing_submodule_aborts_without_output(self):
        source = self.repo("root")
        child = self.repo("child")
        self.submodule(source, child, "vendor/child", "child")
        copy = self.temp / "without-child"
        self.git(self.temp, "clone", "--no-recurse-submodules", source, copy)
        capsule = self.temp / "snapshot.capsule"
        failure = self.cli("pack", copy, capsule, success=False)
        self.assertIn("vendor/child", failure.stderr)
        self.assertIn("missing pinned commit", failure.stderr)
        self.assertFalse(capsule.exists())

    @unittest.skipUnless(shutil.which("git-lfs"), "Git LFS is required for LFS integration")
    def test_missing_and_corrupt_cached_lfs_abort_without_output(self):
        source = self.repo("source")
        content = b"offline binary\x00"
        self.add_lfs_asset(source, content)
        oid = hashlib.sha256(content).hexdigest()
        cached = source / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid
        capsule = self.temp / "snapshot.capsule"
        cached.write_bytes(b"wrong binary!\x00")
        self.assertIn("is corrupt", self.cli("pack", source, capsule, success=False).stderr)
        self.assertFalse(capsule.exists())
        cached.unlink()
        self.assertIn(oid, self.cli("pack", source, capsule, success=False).stderr)
        self.assertFalse(capsule.exists())
        self.assertFalse(cached.exists())

    @unittest.skipUnless(shutil.which("git-lfs"), "Git LFS is required for LFS integration")
    def test_lfs_reference_clone_and_noncanonical_empty_pointer(self):
        source = self.repo("source")
        content = b"found in the reference clone\x00"
        self.add_lfs_asset(source, content)
        lines = ("version https://git-lfs.github.com/spec/v1\n"
                 f"oid sha256:{hashlib.sha256(b'').hexdigest()}\nsize 0\n")
        # Commit a valid but noncanonical empty pointer without running the clean filter.
        (source / "empty.bin").write_text(lines)
        self.git(
            source, "-c", "filter.lfs.process=", "-c", "filter.lfs.clean=",
            "-c", "filter.lfs.required=false", "add", "empty.bin",
        )
        self.git(source, "commit", "-qm", "empty pointer")
        cache_only = self.temp / "reference"
        self.git(self.temp, "clone", "--reference", source, source, cache_only)
        self.assertFalse((cache_only / ".git/lfs").exists())
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", cache_only, capsule)
        self.assertFalse((cache_only / ".git/lfs").exists())
        restored = self.temp / "restored"
        self.cli("unpack", capsule, restored)
        self.assertEqual((restored / "asset file.bin").read_bytes(), content)
        self.assertEqual((restored / "empty.bin").read_bytes(), b"")

    def test_manifest_cannot_hide_a_submodule(self):
        source = self.repo("root")
        child = self.repo("child")
        self.submodule(source, child, "child", "child")
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", source, capsule)
        tampered = self.temp / "incomplete.capsule"
        with ZipFile(capsule) as original, ZipFile(tampered, "w") as corrupt:
            manifest = json.loads(original.read("manifest.json"))
            manifest["repositories"].pop()
            corrupt.writestr("manifest.json", json.dumps(manifest))
            corrupt.writestr("git/0.bundle", original.read("git/0.bundle"))
        self.cli("inspect", tampered)
        target = self.temp / "destination"
        failure = self.cli("unpack", tampered, target, success=False)
        self.assertIn("committed submodule pins", failure.stderr)
        self.assertFalse(target.exists())

    def test_integrity_checks_and_no_clobber(self):
        source = self.repo("source")
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", source, capsule)
        before = capsule.read_bytes()
        self.cli("pack", source, capsule, success=False)
        self.assertEqual(capsule.read_bytes(), before)

        target = self.temp / "target"
        target.mkdir()
        self.cli("unpack", capsule, target, success=False)
        self.assertEqual(list(target.iterdir()), [])

        corrupt = self.temp / "corrupt.capsule"
        with ZipFile(capsule) as original, ZipFile(corrupt, "w") as mutated:
            bundle = bytearray(original.read("git/0.bundle"))
            bundle[-1] ^= 1
            mutated.writestr("git/0.bundle", bundle)
            mutated.writestr("manifest.json", original.read("manifest.json"))
        self.assertIn("integrity check failed", self.cli("verify", corrupt, success=False).stderr)

    def test_bare_sha256_repository_and_executable_symlink(self):
        source = self.repo("source", "--object-format=sha256")
        executable = source / "run"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
        (source / "link").symlink_to("README")
        pin = self.commit(source, "with executable and symlink")
        bare = self.temp / "bare.git"
        self.git(self.temp, "clone", "--bare", source, bare)
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", bare, capsule)
        restored = self.temp / "restored"
        self.cli("unpack", capsule, restored)
        self.assertEqual(self.git(restored, "rev-parse", "HEAD"), pin)
        self.assertEqual(self.git(restored, "rev-list", "--count", "HEAD"), "2")
        self.assertTrue((restored / "link").is_symlink())
        self.assertTrue((restored / "run").stat().st_mode & 0o100)

    def test_linked_worktree_and_incomplete_history(self):
        source = self.repo("source")
        initial = self.git(source, "rev-parse", "HEAD")
        (source / "README").write_text("second\n")
        self.commit(source, "second")
        checkout = self.temp / "worktree"
        self.git(source, "worktree", "add", "--detach", checkout, initial)
        capsule = self.temp / "snapshot.capsule"
        self.cli("pack", checkout, capsule)
        shallow = self.temp / "shallow"
        self.git(self.temp, "clone", "--depth=1", source.as_uri(), shallow)
        incomplete = self.temp / "incomplete.capsule"
        self.assertIn("complete Git history", self.cli("pack", shallow, incomplete, success=False).stderr)
        self.assertFalse(incomplete.exists())


if __name__ == "__main__":
    unittest.main()
