# Adaptive DPI recovery snapshot, 2027-01-02

This branch holds recovery material. Its first commit is parentless. Project workflows are nested within the source snapshot, outside the branch's workflow directory.

## Restore pull request #10 sources

The complete source, tests and build files for the latest assembled #10 tree are in [snapshots/pr10-ef297053](snapshots/pr10-ef297053). The source is the Git tree ef2970536fcc5410624a00ee12c6b68972065b1e, with 583 tracked files. [File inventory](inventory/pr10-ef297053.tsv).

In a new directory with Git and Python installed, run:

    git clone --single-branch --branch recovery/2027-01-02 https://github.com/deadarhimag/adaptive-dpi.git recovery-copy
    cd recovery-copy
    python restore.py ../pr10-restored

[restore.py](restore.py) checks the source tree and all 583 inventory entries, then writes the canonical Git blob bytes to a new directory. This avoids checkout and archive line-ending conversion. A successful restore prints the exact source tree above.

Start with the restored project's README and its build, testing and quality-gate documents. Install compatible JDK, Android SDK/NDK and Python using the versions pinned by the source. Access to package dependencies is separate from the Git snapshot.

## Reference points at recovery time

- Published main commit: aa8ff9506589df62716bb9ad265b2c724fb4bb34.
- Published draft pull request #10 head: fca6c31fe80b01b70bb8838eaef56b77ba6104cf.
- Snapshot source tree: ef2970536fcc5410624a00ee12c6b68972065b1e. Local assemble, JVM and lint completed. Emulator acceptance remained open.
- [Recovery status and public references](RECOVERY-STATUS.md)
- [Separate unfinished changes with exact inputs](deltas/README.md)

This backup contains source and public recovery instructions. Toolchain caches, signing material, devices, run evidence and workstation configuration are held separately.
