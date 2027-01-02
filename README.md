# Adaptive DPI recovery snapshot, 2027-01-02

This branch holds recovery material. Its first commit is parentless. Project workflows are nested within the source snapshot, outside the branch's workflow directory.

## Restore pull request #10 sources

The complete source, tests and build files for the latest assembled #10 tree are in [snapshots/pr10-ef297053](snapshots/pr10-ef297053). The source is the Git tree ef2970536fcc5410624a00ee12c6b68972065b1e, with 583 tracked files. [File inventory](inventory/pr10-ef297053.tsv).

Run these commands in a new directory with Git installed:

    git clone --single-branch --branch recovery/2027-01-02 https://github.com/deadarhimag/adaptive-dpi.git recovery-copy
    git -C recovery-copy rev-parse HEAD:snapshots/pr10-ef297053
    git -C recovery-copy archive --format=zip --output=pr10-source.zip HEAD:snapshots/pr10-ef297053

The second command must return the tree above. Extract the ZIP into a new project directory. The inventory records mode, Git blob ID, SHA-256 and length for each file. Start with the extracted project's README and the build, testing and quality-gate documents. Install compatible JDK, Android SDK/NDK and Python using the versions pinned by the source. Access to package dependencies is separate from the Git snapshot.

## Reference points at recovery time

- Published main commit: aa8ff9506589df62716bb9ad265b2c724fb4bb34.
- Published draft pull request #10 head: fca6c31fe80b01b70bb8838eaef56b77ba6104cf.
- Snapshot source tree: ef2970536fcc5410624a00ee12c6b68972065b1e. Local assemble, JVM and lint completed. Emulator acceptance remained open.
- Additional unfinished source changes and the public recovery inventory are recorded separately when reviewed. The snapshot can be restored independently of those additions.

This backup contains source and public recovery instructions. Toolchain caches, signing material, devices, run evidence and workstation configuration are held separately.
