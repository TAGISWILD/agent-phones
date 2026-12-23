# Agent Phones

**Give your AI agent a persistent Android phone. Watch it work and take control when you need to.**

Agentic OS (`aos`) runs Android locally using the Android Emulator. Your agent can use the [CLI](#cli-and-batches), [MCP](#mcp) or [REST API](#rest) to operate the same phone you see in your browser. Apps, files and sign-ins survive restarts.

[Agentic Android preview](https://ethiccode.in/agentic-android/) · [First run](#first-run) · [Try the demo](#try-the-demo) · [Share the screen](#share-the-screen) · [Platform checks](https://github.com/TAGISWILD/agent-phones/actions/workflows/platforms.yml) · [Current limits](#current-limits) · [Contribute](CONTRIBUTIONS.md) · [Contributors](#contributors)

![Agentic OS dashboard showing a ten-second timer entered by an agent, the activity log and the Take control button](docs/dashboard.jpg)

*The agent opened Clock, selected Timer and entered ten seconds. You can take over before it presses Start.*

## Try the demo

After [setting up a phone](#first-run), open the [local dashboard](http://127.0.0.1:8765/) and run these commands in a second terminal. Use a fresh phone with Google Clock installed and an empty timer. For Windows, replace `./aos` with `.\aos.cmd`.

```sh
./aos open pixel com.google.android.deskclock
./aos click pixel tab_menu_timer
./aos click pixel timer_setup_digit_1
./aos click pixel timer_setup_digit_0
./aos inspect pixel --readable
```

The commands use Android resource IDs so they work without fixed screen coordinates. To try the same workflow with a JSON batch, run `./aos batch pixel examples/timer.json`. If Clock is unavailable, try [the Settings example](examples/settings.json).

## First run

Clone this repository and open its directory.

```sh
git clone https://github.com/TAGISWILD/agent-phones.git
cd agent-phones
```

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), a JDK compatible with your Android SDK tools and the [Android SDK command-line tools](https://developer.android.com/studio#command-tools). AOS uses Python 3.11 or newer through uv. You can use an existing Android Studio SDK or install just the command-line tools under `<SDK>/cmdline-tools/latest/bin`. Make sure `java` is on PATH or set `JAVA_HOME`.

| Host | Default SDK directory | Android image ABI | Hardware acceleration |
| --- | --- | --- | --- |
| Windows x64 | `%LOCALAPPDATA%\Android\Sdk` | x86_64 | Windows Hypervisor Platform (WHPX) |
| Linux x86-64 | `~/Android/Sdk` | x86_64 | KVM with access to `/dev/kvm` |
| macOS on Apple silicon | `~/Library/Android/sdk` | arm64-v8a | Hypervisor.framework |
| macOS on Intel | `~/Library/Android/sdk` | x86_64 | Hypervisor.framework |

Run the commands from this folder. On Windows use native PowerShell or Command Prompt. Replace `./aos` with `.\aos.cmd` in the other examples.

**Windows (PowerShell)**

```powershell
.\aos.cmd doctor
.\aos.cmd setup
.\aos.cmd create pixel --agent Codex
.\aos.cmd start pixel
.\aos.cmd serve
```

**Linux and macOS**

```sh
./aos doctor
./aos setup
./aos create pixel --agent Codex
./aos start pixel
./aos serve
```

Open [the dashboard](http://127.0.0.1:8765/). To use Google Play, add `--play-store` to both `setup` and `create` on your first run. This avoids downloading the standard image as well.

- `doctor` reports OS, CPU, selected SDK and images. When the emulator is installed, check `acceleration_check` for its actual [hardware acceleration status](https://developer.android.com/studio/run/emulator-acceleration). On Windows enable virtualization in firmware and Windows Hypervisor Platform. On Linux check KVM permissions. [Google's host requirements](https://developer.android.com/studio/install) exclude ARM Windows and ARM Linux. AOS warns on those hosts and skips automatic SDK installation.
- Set `ANDROID_HOME` to override discovery. AOS also recognizes `ANDROID_SDK_ROOT`, standard installation folders, Homebrew and SDK tools on PATH. For a custom path use `$env:ANDROID_HOME = 'D:\Android\Sdk'` in PowerShell or `export ANDROID_HOME="$HOME/Android/Sdk"` in a Unix shell.
- `setup` requests only missing platform tools, the emulator and the selected Android 16 system image through sdkmanager. Review any license prompts in the terminal. New phones reuse the installed image. Keep the SDK and phone data on the local machine. Create a new phone when moving to a different CPU architecture.

## Use an existing phone

Run these from the project directory. The launcher uses `uv` and the locked Python environment.

```sh
./aos list
./aos start pixel
./aos apps pixel
./aos inspect pixel
./aos batch pixel examples/settings.json
./aos screenshot pixel pixel.png
```

The sample resets the Settings navigation stack, selects Network & internet, waits for Internet and presses Home. It assumes English labels. Starting an online phone returns its current state.

Run `./aos serve` to start the [local dashboard](http://127.0.0.1:8765/) and REST API. Use `--port 8766` to choose another port. Ctrl+C stops a foreground server. Closing the browser leaves Android running. Use **Stop** or `./aos stop pixel` to free memory while keeping apps, accounts and files on disk.

## Share the screen

**Grid** shows all registered phones, including who has control. It refreshes visible online screens one at a time. Select a tile to open that phone. Keyboard input stays disabled in grid view, and switching views never changes ownership.

Use the **moon or sun** to change the dashboard theme. In single-phone view the selected phone follows when it is online and you have control. You can also choose **Sync phone theme** after taking control. Switching themes in the grid affects only the dashboard. Android apps can override the system theme.

Select **Take control** to block new agent commands. A running batch stops at its next action boundary. A tap or install already in progress can finish. Click to tap, drag to swipe, hold to long-press, or focus a field and type. The toolbar includes Android navigation, text entry, the app launcher, APK upload, screenshots and focus mode. Use **Inspect → Read screen** to see UI elements. Clicking an element taps the center of its last recorded bounds. Refresh after the screen changes.

**Release to agent** allows new commands. Interrupted batches stay stopped. The next agent should inspect the current screen first. Control persists across reloads and restarts. Owners can also use `./aos take pixel` and `./aos release pixel`.

The phone name selects a device. The agent name labels activity and does not enforce an identity. This is a single-user tool for trusted local agents. Anyone with the same local OS account or direct ADB access can bypass the handoff. Use test accounts when possible. Treat screenshots, UI text, logcat and device data as sensitive.

## Phone storage and resource usage

Use unique lowercase IDs of up to 31 characters starting with a letter. Digits, underscores and hyphens are allowed. The dashboard also creates phones with **+**. Android runs headless with a 720 × 1600 display, two virtual CPU cores, a requested 2 GB of RAM and no Quick Boot snapshots. The emulator may increase the RAM allocation. Each additional phone consumes storage and each running phone uses memory. Check free space with `./aos doctor`. If the emulator reports insufficient space for the userdata partition, the start error and dashboard show the available and required capacities when reported. Free space on the volume containing the AVD and retry. Keep existing phone data intact. The browser slows down preview requests on an unchanged screen and pauses polling in hidden tabs. The CLI loads the dashboard and MCP libraries only when those commands run. Use `stop` to release emulator memory between sessions.

The default storage directory is `~/.agentic-os` on Unix and `%USERPROFILE%\.agentic-os` on Windows. Override it with the same absolute `AOS_HOME` for all three interfaces. Android data is in `avd/`, and each phone has metadata, the last 100 activity records and an emulator log under `phones/<id>/`. The activity feed omits typed text and screen contents. The CLI checks the registered AVD name before sending commands. Existing Android Studio phones stay outside the registry.

### Remove a phone

Stop the phone and release owner control. In single-phone view, choose **Delete**, check the storage estimate and type the phone ID. The local CLI equivalent is `./aos delete pixel`. Both permanently remove the virtual device, its apps, files, sign-ins and activity. This cannot be undone.

For scripts, `./aos delete pixel --yes` skips the prompt. The CLI trusts anyone with local shell access. Dashboard deletion requires the owner session. The agent REST token and MCP cannot delete phones.

### Optional Google Play image

To use the Play Store, create a separate phone with Google's Android 16 Play Store image. This leaves existing phones, app data and logins intact. The new phone needs its own sign-in. Check available disk space and `play_store_installed` in `./aos doctor` before downloading the image.

```sh
./aos setup --play-store
./aos create play --agent Codex --play-store
./aos start play
```

Google documents the differences between [Play Store and Google APIs images](https://developer.android.com/studio/run/managing-avds). A virtual phone can still fail app-specific hardware and integrity checks.

## CLI and batches

```sh
./aos install pixel path/to/app.apk
./aos open pixel com.android.settings
./aos click pixel 'Search Settings'
./aos text pixel 'display'
./aos key pixel back
./aos tap pixel 320 400
./aos swipe pixel 350 1200 350 350 --ms 350
./aos logs pixel --lines 50
./aos activity pixel
printf '%s' '[{"op":"key","key":"home"},{"op":"inspect"}]' | ./aos batch pixel -
```

Batches accept 1–100 ordered steps. The entire input is validated first. Execution stops at the first failure and earlier actions remain applied. The CLI prints JSON results to stdout and errors to stderr. A nonzero exit status signals failure.

| Operation | Required fields | Optional fields |
| --- | --- | --- |
| open | package or url | reset_task (package only, default false) |
| close | package | |
| theme | mode (dark or light) | |
| animations | | mode (status, on or off, defaults to status) |
| push (local CLI only) | source, destination | |
| tap | x, y | |
| swipe | x, y, x2, y2 | ms (default 300) |
| key | key | |
| text | text | |
| click | label | scroll (down or up), max_swipes (default 5), timeout (default 8 seconds or 30 when scrolling) |
| wait_for | label | timeout in seconds (default 8) |
| wait | ms | |
| inspect | | |

Open resumes existing app state by default. Use `open pixel com.android.settings --reset-task` for a repeatable launch from the main screen. This clears that app’s task stack and may discard unsaved edits.

### Test an app

```sh
./aos push pixel ./sample.pdf /sdcard/Download/
./aos open pixel --url 'myapp://settings'
./aos close pixel com.example.app
./aos theme pixel dark
./aos animations pixel
./aos animations pixel off
./aos animations pixel on
```

Use a web URL or a deep link with a host and an installed handler. `close` force-stops the package and can discard unsaved work. `push` copies one local file into shared storage under `/sdcard/` and can overwrite an existing file. Only the CLI and local CLI batches accept host file paths for this operation. These actions respect owner takeover and record activity.

If a screen keeps returning `ui_not_idle`, try disabling animations on that phone. This sets the window, transition and animator scales to zero. Turning animations on sets all three to 1. Android keeps the setting across restarts. Apps with custom animations may still need a screenshot. AOS leaves the original settings alone until you change them.

Send `[{"op":"animations","mode":"off"},{"op":"animations"}]` to REST `POST /api/phones/pixel/batch` or as the `steps` argument to MCP `run_batch`. Each result reports the mode and individual scales.

### Finding controls

Use `./aos inspect pixel --readable` for one control per line with center coordinates, text, descriptions and short resource IDs. Plain `inspect` keeps the JSON output. Labels sharing a tap target appear once per label, with the target’s center. Separate buttons with identical text stay distinct. Flags include `tap`, `checked`, `selected` and `scrollable`.

```text
 360, 920  Delete 1 item?
 360,1352  Delete 1  (tap)
```

Each screen read attempts at most two UI dumps (18 seconds each, with a 0.4 second pause). If Android stays busy or the dump times out, errors include `reason` (`ui_not_idle` or `ui_dump_timeout`) and `fallback: "screenshot"`. After checking control, request a fresh image with `./aos screenshot pixel screen.png`, REST `GET /api/phones/pixel/screenshot` or MCP `screenshot`. AOS never saves an image automatically on failure. Avoid reusing earlier coordinates.

```sh
./aos open pixel com.android.settings --reset-task
./aos click pixel 'About emulated device' --scroll down
./aos open pixel com.google.android.deskclock
./aos click pixel tab_menu_timer
./aos click pixel timer_setup_digit_1
```

Both `click` and `wait_for` match exact text, descriptions and full resource IDs first, then the short name after `:id/`. Matching ignores case. Labels sharing one clickable ancestor resolve to a single target. When different controls match, use a unique full ID or inspect and tap by coordinates.

Ordinary clicks and waits never move the list. Android can omit off-screen rows entirely. AOS reports a confirmed off-screen match only if Android exposes it outside the visible bounds. Otherwise it reports a visible miss. In a batch use `{"op":"click","label":"About emulated device","scroll":"down","max_swipes":5}`. Down searches for later rows by swiping upward. Up searches for earlier rows. Search stops on a repeated screen, an app change, multiple scroll areas, the swipe limit or timeout. Timeouts govern retries between UI dumps. A dump can take several seconds. Failed searches leave any completed swipes in place.

Keys include home, back, recents, enter, delete, tab, space, escape, up, down, left, right, wake, power, volume_up and volume_down.

## REST

The server binds to IPv4 loopback. Keep the bearer token private. The dashboard uses a separate session credential for owner operations.

```sh
base=http://127.0.0.1:8765/api/phones
auth="Authorization: Bearer $(cat "${AOS_HOME:-$HOME/.agentic-os}/api-token")"
curl -fsS -H "$auth" "$base"
curl -fsS -H "$auth" -H 'Content-Type: application/json' \
  --data-binary @examples/settings.json "$base/pixel/batch"
curl -fsS -H "$auth" "$base/pixel/screenshot" -o /tmp/pixel.png
```

| Method | Route under /api/phones | Data |
| --- | --- | --- |
| GET | /{id} | Phone status |
| POST | collection root | JSON with name, optional agent and optional play_store boolean |
| POST | /{id}/start or /{id}/stop | Start returns immediately. Poll status until online |
| POST | /{id}/batch | JSON array |
| POST | /{id}/install | Multipart file field named file |
| GET | /{id}/apps or /{id}/activity | Packages or recent events |
| GET | /{id}/screenshot | PNG, or JPEG with ?preview=true |
| GET | /{id}/logs | Optional lines from 1 to 1000 |

## MCP

Use the absolute path to the launcher as a stdio server command with the argument `mcp`. For a Codex client, adapt this entry to the checkout location.

```toml
[mcp_servers.agentic_os]
command = "/absolute/path/to/agent-phones/aos"
args = ["mcp"]
```

For Windows, use uv directly so the MCP client can launch the server without a shell.

```toml
[mcp_servers.agentic_os]
command = "uv"
args = ["run", "--project", 'C:\Projects\agent-phones', "--locked", "--no-dev", "--inexact", "python", "-m", "agentic_os.cli", "mcp"]
```

The tools are `list_phones`, `phone_power`, `list_apps`, `run_batch`, `inspect_screen`, `screenshot`, `install_apk` and `logcat`. Choose CLI for shell work, MCP for a connected agent and REST for local programs. Create the phone through the CLI or dashboard first.

## Current limits

- **App compatibility** depends on the emulator image and the app. AOS checks for recorded startup crashes. A successful launch request alone does not establish that an app works. See the [Android 16 launch comparison](docs/startup-compatibility.md) for the reported Clash of Clans startup failure on Apple silicon.
- **Screen inspection** relies on Android accessibility data. If a screen changes too often for Android to return a UI tree, use `./aos screenshot pixel screen.png`.
- **Failed batches** preserve earlier actions. CLI, REST and MCP execution errors include `completed_steps`, the one-based `failed_step`, `failed_op` and a `recovery` hint. After owner release, inspect the screen before sending any remaining actions. Even the failed step may have changed the screen. Cleanup, including Home, requires an explicit action.

Default phones use Android 16 Google APIs without the Play Store. Install compatible single APKs directly. Apps requiring certified hardware, Play Integrity, cellular service, protected display capture or particular sensors may have limited functionality. Audio and cameras are disabled. The dashboard polls screenshots, so gestures and animations have some lag. Text injection accepts printable ASCII. Custom drawing and protected screens may expose few UI elements.

## Development

Run `uv run --locked pytest -q` and `uv run --locked ruff check agentic_os tests`. The tests use isolated state and simulated Android responses. The platform workflow checks the native launcher and Python suite on Windows, Linux and macOS. It does not boot an Android device. To check a real device, run the Settings example. The bundled icons are from Lucide under the [included license](agentic_os/static/lucide-LICENSE.txt).

## Follow agent progress

The dashboard shows live work below **Device control**. Android batches report their current action and step count. APK installation reports its size. The activity timeline retains completed steps. For work on the host computer, the agent can report a task separately, even when the Android screen is unchanged.

```sh
./aos report pixel "Build app" --detail "Compiling resources"
./aos report pixel "Build app" --detail "Packaging" --percent 80
./aos report pixel "Build app" --detail "APK ready" --state done
```

Use `--state failed` if a task stops with an error. Running reports expire after five minutes without an update. Completed cards stay visible for 15 seconds. The authenticated endpoint `GET /api/phones/{id}/progress` returns the latest host and Android reports. The dashboard only shows work reported through Agentic OS.

## Contributors

Thanks to everyone who has helped build Agent Phones. This list updates automatically when a new contributor’s pull request merges into `main`.

<!-- contributors:start -->
<a href="https://github.com/TAGISWILD"><img src="https://github.com/TAGISWILD.png?size=128" width="58" height="58" alt="@TAGISWILD" title="@TAGISWILD"></a>
<a href="https://github.com/Aashutosh-Mahajan"><img src="https://github.com/Aashutosh-Mahajan.png?size=128" width="58" height="58" alt="@Aashutosh-Mahajan" title="@Aashutosh-Mahajan"></a>
<a href="https://github.com/pavitraboga"><img src="https://github.com/pavitraboga.png?size=128" width="58" height="58" alt="@pavitraboga" title="@pavitraboga"></a>
<!-- contributors:end -->

[See all contributors](https://github.com/TAGISWILD/agent-phones/graphs/contributors) · [Find an open issue](https://github.com/TAGISWILD/agent-phones/issues) · [Read the contribution guide](CONTRIBUTIONS.md)
