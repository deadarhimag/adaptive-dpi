# Unfinished source changes

Each directory preserves a separate line of work. The patch files are LF Git patches. Apply them only in a clean, disposable Git index. Verify a patch with `git apply --cached --check` before applying it, and compare `git write-tree` with the listed result.

## Hosted NEW_SAVE R2

The [Basic context patch](hosted/basic-readiness.patch) is already present in the `ef297053` snapshot. Reversing it in a disposable index gives `599a6a5a543ef38744af24e96e79ab3aaefaa178`. Applying [Hosted window R2](hosted/hosted-window-r2.patch) to that tree gives `f53062563e54357d4689939b2b03cf5c02a27df7`. Both transformations were reproduced from the exact published snapshot. Hosted R2 reached source acceptance. APK verification and operator acceptance were pending.

## Diagnostic reporting

The original path was `b5c9d4e3` through common reporting and Gradle to `e259abf4a39408306d50cc437cb0f98407d7f0db`, then the host corrections gave `4b4e008c8bb6d9d4e859a5d48d495325ee12a385`. A separate mechanical round trip was verified on the preserved `ef297053` sources:

| Apply in order | Git tree after application |
| --- | --- |
| [Common reporting](diagnostic-reporting/01-common.patch) | `89888b4261b68d9ac68a245e4e6a01d96ff6488a` |
| [Ordinary Gradle reporting](diagnostic-reporting/02-ordinary-gradle.patch) | `439c5e79df1e8b117c6e1ad9c41556b3b6d2025b` |
| [Host corrections](diagnostic-reporting/03-host-corrections.patch) | `3ff956ffa6c065861bda2fac8eed1210556a92f2` |

These are reporting changes. The recovery round trip does not record a build or runtime result for the resulting tree.

## Startup guest-stage reporting

[Startup guest-stage R2](startup-reporting/guest-stage-r2.patch) targets `a5307e4dc13f432f34d3991beb65b4af9cfaa27c`, with intended result `0eb6e69898bec78a8aa142a5e203670915b90424`. The four exact [input files](startup-reporting/preimage/scripts) are included for a focused patch round trip. Their Git blobs match the patch's full `index` lines. They are inputs for this variant, separate from the diagnostic reporting series. The four-file capsule does not supply the unchanged files of the historical base tree.

## Startup direct-frame observation

[Startup display R2](startup-display/README.md) is a separate AndroidTest source delta against 599a. Its original source tree and reverse round trip were reproduced from the recovery snapshot.
