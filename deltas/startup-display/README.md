# Startup display and frame observation R2

[Direct-frame and visual-category patch](direct-frame-r2.patch) is the independent AndroidTest source candidate `bc0150341543b63528cfcef16206d1d008493d0a`, based on `599a6a5a543ef38744af24e96e79ab3aaefaa178`. Its SHA-256 is `eaac95cbda4607dffd293e4ac933f268250c9ee90b88d1daef4960a67b3ee192`. Both source trees use the 11-step plan `a724bd19ab36b3a68b26ca5836cddd753ff3f704790a1cf38d853e4bde5f6131`.

To reproduce the base in a disposable index, reverse [Basic readiness](../hosted/basic-readiness.patch) from the exact `ef297053` snapshot, then apply `direct-frame-r2.patch`. The candidate has 586 tracked paths and 222 APK inputs. The frame markers and bar categories describe the sampled frame. Window and time binding are separate checks. Independent source checks were recorded before the stop. Physical builds, runtime calibration and operator results remained pending.

This AndroidTest variant and [Startup guest-stage reporting](../README.md#startup-guest-stage-reporting) are separate recovery entries.
