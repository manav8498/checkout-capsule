"""Create and restore a tiny nested project while the originals are unavailable."""

from pathlib import Path
import os
import subprocess
import tempfile


FIXTURE_ENV = {
    name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "GIT_LFS_"))
}
FIXTURE_ENV.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def run(*args):
    subprocess.run(args, check=True, env=FIXTURE_ENV)


def git(directory, *args):
    run("git", "-C", directory, *args)


def commit(directory, message):
    git(directory, "add", "--all")
    git(
        directory, "-c", "user.name=Capsule Demo", "-c", "user.email=demo@example.invalid",
        "commit", "--quiet", "-m", message,
    )


def main():
    with tempfile.TemporaryDirectory(prefix="checkout-capsule-demo-") as temp:
        scratch = Path(temp)
        leaf, driver, project = (scratch / name for name in ("firmware", "driver", "project"))
        for directory in (leaf, driver, project):
            git(scratch, "init", "--quiet", "--template=", "--initial-branch=main", directory)

        git(leaf, "lfs", "install", "--local", "--skip-repo")
        git(leaf, "lfs", "track", "--filename", "firmware.bin")
        firmware = bytes(range(256)) * 8
        (leaf / "firmware.bin").write_bytes(firmware)
        commit(leaf, "Add firmware asset")

        git(driver, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", leaf.as_uri(), "firmware")
        commit(driver, "Pin firmware")
        git(project, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", driver, "vendor/driver")
        git(project, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive", "--quiet")
        commit(project, "Pin driver")
        git(project / "vendor/driver/firmware", "lfs", "fetch", "origin", "HEAD")
        pin = subprocess.check_output(
            ["git", "-C", project, "rev-parse", "HEAD"], text=True, env=FIXTURE_ENV
        ).strip()

        capsule, restored = scratch / "firmware.capsule", scratch / "restored"
        run("checkout-capsule", "pack", project, capsule)
        for directory in (leaf, driver, project):
            directory.rename(scratch / f"{directory.name}-unavailable")
        run("checkout-capsule", "verify", capsule, "--expect-commit", pin)
        run("checkout-capsule", "unpack", capsule, restored, "--expect-commit", pin)
        actual = (restored / "vendor/driver/firmware/firmware.bin").read_bytes()
        if actual != firmware:
            raise RuntimeError("the restored firmware does not match")
        git(restored, "submodule", "status", "--recursive")
        print(f"Restored {len(actual):,} firmware bytes and both pinned submodules.")


if __name__ == "__main__":
    main()
