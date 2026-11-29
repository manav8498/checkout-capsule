# Research and public trials

Reviewed November 29, 2026. The target user already has permission to obtain a repository and needs to hand a specific working checkout to a colleague or build machine that cannot reach its original Git or LFS servers.

## Evidence of the problem

- A Raspberry Pi SDK user described transferring the SDK to a machine without GitHub or HTTPS access. The suggested procedure makes a separate bundle for each submodule and then changes how the offline copy locates those bundles. Raspberry Pi's own tool installer checks for five dependency directories so it can detect SDK copies that would otherwise partly work. [Original transfer request](https://stackoverflow.com/questions/78997427/git-bundle-top-level-repo-and-also-submodules) · [Pico installer](https://github.com/raspberrypi/pico-sdk-tools/blob/main/installer/install_pico_tools.py)
- Git LFS users asked for an offline bundle workflow upstream and shared scripts for moving LFS objects separately. LFS pointer files encode payload identity and size while the bytes live in a separate object store. OpenPRA, a public research codebase, documents both recursive submodules and the risk of getting LFS pointer files in place of PDFs. [Git LFS issue #1755](https://github.com/git-lfs/git-lfs/issues/1755) · [LFS specification](https://github.com/git-lfs/git-lfs/blob/main/docs/spec.md) · [OpenPRA repository](https://github.com/openpra-org/openpra-monorepo)
- The failed handoff is easy to miss. A normal bundle can validate and clone, but verification of that bundle concerns its Git objects and prerequisites. The receiving machine still needs any referenced submodule repositories and LFS payloads. [Git bundle manual](https://git-scm.com/docs/git-bundle.html) · [Git submodule manual](https://git-scm.com/docs/git-submodule) · [LFS checkout manual](https://github.com/git-lfs/git-lfs/blob/main/docs/man/git-lfs-checkout.adoc)

## Existing approaches reviewed

| Approach | What it covers |
| --- | --- |
| [Git bundle](https://git-scm.com/docs/git-bundle.html) | Standard offline transport for Git refs and objects. |
| [git-archive-all](https://github.com/roehling/git-archive-all) | Recursive submodule files in a source archive. |
| [J.U.S.T. Airgap Mirror](https://visionsystemsinc.github.io/vsi_common/just/plugins/just_git_airgap_repo.auto.html) | A process for moving bundles into internal Git mirror servers and setting up the submodule origins there. |
| [iagitup](https://github.com/gdamdam/iagitup) | Archive-oriented workflow that exports Git history, LFS, and submodules as separate artifacts with manual recovery instructions. |
| [backup-git-repos](https://github.com/alrayyes/backup-git-repos) | Forge-wide local mirrors and tarballs with Git LFS support. |
| [Ward](https://github.com/stuckanovite/ward) | Local repository archival with a scratch clone and a comparison of refs and HEAD. |
| [Bundle Drill](https://github.com/KanadeK/bundle-drill) | Restore rehearsal for a chain of Git bundles in a bare repository. |
| [LFS Archive Guard](https://github.com/KanadeK/lfs-archive-guard) | Offline payload verification for release ZIPs using committed LFS checksums. |

The gap identified in this scan is a single transfer artifact that a recipient can unpack into working Git repositories at every exact pin, with LFS bytes hydrated and checked on a fresh machine. Checkout Capsule derives that dependency inventory from the selected tree again on the receiver, so a self-consistent but incomplete manifest fails verification. This is a finding from the tools reviewed and public user reports. Adoption and willingness to install the tool still need evidence from real users.

Other candidates had closer coverage. GitHub added job-condition debugging, and an existing open-source simulator handles trigger, matrix, and skip explanations. EnvLens and Compose EnvKit already cover much of environment-variable provenance. Several Restic tools already automate restore drills. [GitHub Actions changelog](https://github.blog/changelog/2026-01-29-github-actions-smarter-editing-clearer-debugging-and-a-new-case-function/) · [Workflow simulator](https://github.com/barbarkaragul-oss/why-didnt-my-job-run) · [EnvLens](https://github.com/EricGrill/envlens) · [Compose EnvKit provenance package](https://pkg.go.dev/github.com/InfernalRabbit/compose-envkit@v0.5.1/internal/provenance) · [Restic Drill](https://github.com/iacosta3994/restic-drill) · [Restic Verify](https://github.com/Mariomarquezt/restic-verify)

## Public trials

The trials moved the source directory away and ran restore under a macOS sandbox that denied network access. A test socket connection under the same sandbox was denied.

| Fixture | Observed result |
| --- | --- |
| [Raspberry Pi Pico SDK 2.2.0](https://github.com/raspberrypi/pico-sdk/tree/2.2.0), root `a1438dff1d38bd9c65dbd693f0e5db4b9ae91779` | Restored the SDK and all six pinned submodules, including `lib/mbedtls/framework`. Full submodule IDs and paths matched the original and Git reported a clean working tree. |
| [Apress LFS example](https://github.com/Apress/repo-with-large-file-storage/tree/988ee2a68b485ff14a2be79641df6d953f49e778) | Restored a 207,809,687-byte `LargeFile.zip`. Its SHA-256 was `6e1b890dafa9956b1bdff43b3fd46aaf273085a1d2041bde7efce6cf5eb0262b`, matching the committed pointer. Git reported a clean working tree. |

## Cross-platform end-to-end trial

A local parent repository combined the two public fixtures above as submodules in paths containing spaces. The Pico SDK retained its six pinned dependencies, including its nested framework. The parent also included a tracked symlink. The resulting capsule was 555,250,983 bytes and contained nine Git repositories and one unique LFS object.

The installed wheel packed the fixture on macOS with networking denied. After the source was moved out of the way, a fresh Linux container with Docker networking set to `none` received only the wheel and capsule as a read-only mount. The Linux kernel reported no external route. Both `verify` and `unpack` passed against the independently recorded root commit. Nine Git worktrees reported clean status and matched their expected commit IDs. The symlink remained intact, and the restored 207,809,687-byte LFS ZIP matched its committed SHA-256 and opened with 14 entries.

A modified copy of the same capsule passed the ZIP reader's integrity checks after the LFS payload was changed and the ZIP checksums were recalculated. Checkout Capsule rejected the SHA-256 mismatch and left the destination absent. Two simultaneous pack operations and then two simultaneous unpack operations targeting the same paths each produced one success and one no-overwrite error. The resulting archive verified and the winning checkout contained the expected bytes.

All ten automated integration tests passed again on macOS with network access blocked and on Linux in a network-disabled container.

The self-contained integration suite exercises nested submodules with a changed working pin, LFS data shared by more than one repo, missing and corrupt cache data, an incomplete manifest, linked worktrees, shallow history, SHA-256 repositories, and destination collisions. The public trials verify source checkout recovery. Building firmware and installing dependencies fall outside this product's scope.
