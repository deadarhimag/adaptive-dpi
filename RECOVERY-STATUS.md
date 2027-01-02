# Recovery scope and reference points

## Published source and pull requests

The verified recovery source is the 583-file Git tree `ef2970536fcc5410624a00ee12c6b68972065b1e`. The first recovery commit was `352b81dec39dd478c8ded89eb4ecd0a639922c43`. The snapshot has a local assemble, JVM and lint result. Emulator acceptance remained open.

At the recovery cutover, `main` was `aa8ff9506589df62716bb9ad265b2c724fb4bb34`, and [PR #10](https://github.com/deadarhimag/adaptive-dpi/pull/10) was open as a draft at `fca6c31fe80b01b70bb8838eaef56b77ba6104cf`. PR #10 was the only open pull request. The older `reset-audit-20261231` inventory started at main `75187c9b5720619a69569c596eb473ee784315fa`.

| PR from the earlier inventory | GitHub state at cutover | Public reference |
| --- | --- | --- |
| [#13](https://github.com/deadarhimag/adaptive-dpi/pull/13) | Closed without a direct merge record | `73a594ca53c239ed50fd1f377700e26466b915fe` (head) |
| [#14](https://github.com/deadarhimag/adaptive-dpi/pull/14) | Closed without a direct merge record | `113520b8e2b24c2f183141882a49d7f7cb7fb550e` (head) |
| [#16](https://github.com/deadarhimag/adaptive-dpi/pull/16) | Closed without a direct merge record | `6de2d24568a9caf28d64cb08a49d7f7cb7fb550e` (head) |
| [#47](https://github.com/deadarhimag/adaptive-dpi/pull/47) | Merged | `9eeb283f0f8fec7249ef7d15269e9e1f717860f0` |
| [#61](https://github.com/deadarhimag/adaptive-dpi/pull/61) | Merged | `075b7d58e897c4c0d24b6b1702e1c217e6d47f03` |
| [#62](https://github.com/deadarhimag/adaptive-dpi/pull/62) | Merged | `15d86a486b9b3cc2f2b27afd723c6d8d9f80d471` |
| [#69](https://github.com/deadarhimag/adaptive-dpi/pull/69) | Merged | `4d76fdd2a5ef322a9fe25355f03eadcee678200d` |
| [#75](https://github.com/deadarhimag/adaptive-dpi/pull/75) | Merged | `b32871a8519a0b94ad5f4e7bee67788f0f69c8f3` |
| [#76](https://github.com/deadarhimag/adaptive-dpi/pull/76) | Merged | `aa8ff9506589df62716bb9ad265b2c724fb4bb34` |

## Unfinished source changes

[Recovery deltas](deltas/README.md) contains reviewed source changes with pinned inputs and restore order. Hosted and the reporting variants remain separate. Their presence records recoverability of the source changes.

## Coverage and separately held material

- The seven modified documents in the project working copy were compared against the public branch tips. All added nonblank text was already present in published versions of the same documents. Six whole-file combinations differed, so their local arrangement and deletions were left with the working copy. The published material remains available at the project refs.
- The previous inventory lists 380 research file entries. All 380 were present at their inventory locations during this recovery check. No exact listed blob matched the 60 published tips checked for that inventory. Those research working copies and their supporting material remain separate. A first privacy screen flagged 88 entries for individual classification. Every research group contained at least one flagged entry, so the complete groups remain with the separate holder. Individual publication and clean reconstruction of those working copies are open.
- The six local settings and compatibility catalogue files identified in the older inventory have no confirmed public recovery reference in this branch.
- Workstation management, private test fixtures, device profiles, keys, dependency caches, binary results and run records are outside this source branch. Recovery of those items depends on their separate backups.
