# Comparing Android 16 startup failures

[Issue #1](https://github.com/TAGISWILD/agent-phones/issues/1) reports repeated exits during Clash of Clans startup on an Apple silicon Mac, including after reinstalling the game. The report does not establish a cause or a working configuration.

## Repeat the launch check

Use a dedicated Android 16 Google Play phone on Apple silicon with the official game installed. Replace `play` with the assigned ID. Check `./aos list` for owner control and wait for release before each attempt.

1. Record the macOS version, CPU family, Android Emulator version and system image revision from the host and SDK Manager. Record the game version from Android Settings under Apps. Use the same game build across comparisons.
2. Start from a stopped test phone with `./aos start play`. Record the configured graphics mode. AOS creates phones with `hw.gpu.mode=auto`. This setting alone does not identify the renderer that the emulator selected.
3. Run `./aos open play com.supercell.clashofclans` once. Observe the dashboard for 30 seconds. Record whether the main screen appeared, the game exited, or startup was still in progress. Keep the visual outcome separate from the command result.
4. Repeat from a fresh boot of the same test phone. For additional comparisons, change one variable at a time on dedicated test devices. Compare emulator versions, system image revisions and [supported graphics modes](https://developer.android.com/studio/run/emulator-acceleration#accel-graphics) separately. Leave existing user phones and their data intact.

## Interpret the result

AOS checks for new Android exit records shortly after launching. It ignores earlier crashes. A later exit can occur after the check completes. A successful command cannot establish playability.

| Startup diagnostic | Meaning |
| --- | --- |
| `REASON_CRASH` | Android recorded an unhandled Java exception. |
| `REASON_CRASH_NATIVE` | Android recorded a native crash. |
| `crash description` | Android described a crash without either of the two reason codes above. |

These categories follow [Android ApplicationExitInfo](https://developer.android.com/reference/android/app/ApplicationExitInfo). They do not identify the root cause.

Share only the versions, CPU family, configured graphics mode, attempt count, visible outcome and sanitized category. Omit raw logs, device identifiers, local paths, screenshots and account details.
