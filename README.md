# Desktop Restore

Save your Omarchy desktop automatically and restore it after reboot with
**Super+Shift+R**. Runs silently in the background, with no bar widget or notifications.
The only question it asks is whether to add Claude Code and Codex session hooks.

Version **0.6.5** · Omarchy 4 / Lua-based Hyprland · MIT license

[![Checks](https://github.com/dmitry-solomadin/omarchy-desktop-restore/actions/workflows/check.yml/badge.svg)](https://github.com/dmitry-solomadin/omarchy-desktop-restore/actions/workflows/check.yml)

![Desktop Restore — agent sessions, terminals, apps and workspaces](preview.png)

## Features

- **Terminals:** Ghostty, Foot/footclient, Kitty, Alacritty and WezTerm. Reopens
  each in its original emulator and working directory.
- **Agent harnesses:** exact-session resume for OpenCode 1 and 2, Claude Code and
  Codex; default and named herdr sessions.
- **Shared-process fallback:** preserves identifiable agent sessions even when
  several terminal windows share a PID and their individual shell associations
  are unknown. Unique Claude/OpenCode titles retain their saved window slots;
  unmatched sessions use explicitly approximate placement.
- **Regular application windows:** reopens apps such as Signal and browsers such
  as Chrome, Chromium, Brave, Firefox and Zen, using each app's native recovery.
- **Desktop layout:** numbered, named and special workspaces, connected monitors,
  tiled ordering in matching arrangements, floating window position/size and fullscreen state.
- **700 ms save limit:** the final power-menu save has a hard cutoff, so saving
  cannot hold up reboot or shutdown beyond 700 ms. Background checkpoints are automatic.

## Requirements

- Omarchy 4 with Lua-based Hyprland and Quickshell. Developed against
  **Omarchy 4.0.4 / Hyprland 0.56.2**; legacy `.conf` setups are unsupported.
- Python 3.10+, `hyprctl`, `uwsm-app`, `gio`, `systemctl`, `busctl` and GNU `timeout`.

## Install

Run inside your Omarchy session:

```sh
omarchy plugin add https://github.com/dmitry-solomadin/omarchy-desktop-restore --enable
```

What happens next:

1. `omarchy plugin add` asks you to confirm, then downloads and enables the plugin.
2. Within a few seconds, setup adds the **Super+Shift+R** shortcut, the Reboot and
   Shutdown power-menu entries, and two user services, without root:
   `omarchy-desktop-restore.service` saves checkpoints and
   `omarchy-desktop-restore-lifecycle.service` cleans up if the plugin is removed.
   A user post-boot hook starts both.
3. If Claude Code or Codex is installed, a terminal window explains their session
   hooks and asks whether to add them. See [Claude Code and Codex](#claude-code-and-codex).

From then on your desktop is saved automatically. Existing settings are preserved.
Plugin updates refresh the integration on the next load; ordinary shell reloads
do not reinstall or restart it. If you install Claude Code or Codex later, you are
asked about it the next time the shell starts.

### Check the installation

```sh
systemctl --user is-active omarchy-desktop-restore.service omarchy-desktop-restore-lifecycle.service
desktop-restore agent-hooks status
```

Both services should report `active`, and the status shows your answer for each
agent. If setup finds a conflict, it changes nothing and explains why in the
Omarchy shell log. Conflicts include Super+Shift+R already being bound, or
customized Reboot or Shutdown menu entries. To read the log:

```sh
journalctl --user -t omarchy-shell --since today | grep "Desktop Restore:"
```

## Additional agent setup

### Claude Code and Codex

To reopen a Claude Code or Codex window on the same conversation, Desktop Restore
needs to know which session each window holds. It learns this from a small hook
that the agent runs when a session starts and when you send a prompt. The hook
saves only the session ID and working directory, privately under
`~/.local/state/desktop-restore`. It never stores prompts or responses, and
nothing leaves your computer.

**The hooks are only added if you say yes.** When the plugin is first enabled, or
when it later finds a newly installed agent, a terminal window explains this and
asks. Answering yes adds the hooks right away. Answering no is remembered.
Closing the window without answering asks again at a later shell start.
Without the hooks, Claude Code and Codex windows are reported as not restored;
everything else restores normally.

Change your answer at any time:

```sh
desktop-restore agent-hooks enable            # every installed agent
desktop-restore agent-hooks enable claude     # or codex
desktop-restore agent-hooks disable           # removes the hooks again
desktop-restore agent-hooks status
```

Naming an agent that isn't installed yet turns its hooks on for when it is.

The hooks go in `~/.claude/settings.json` and `~/.codex/hooks.json`, alongside
your existing settings and hooks. Custom `CLAUDE_CONFIG_DIR` and `CODEX_HOME`
paths are respected. Disabling, or removing the plugin, takes out only these
hooks and restores the file exactly when nothing else in it has changed.

- **Claude Code:** picks up the hooks automatically. Sessions that are already
  open start recording with their next prompt.
- **Codex:** Codex runs a new hook only after you trust it. Open `/hooks` in
  Codex once and trust the Desktop Restore hooks.

Installs from before version 0.6.5 added the hooks without asking. Updating
removes those hooks and asks the same question, so nothing stays on without a yes.
A hook is recognised by its command, so that holds even if its timeout or the entry
around it was edited since. A longer command that you built around the hook's is
left alone; Desktop Restore keeps reporting it until you take it out.
Until you answer, Claude Code and Codex windows are not restored.

Missing, stale or ambiguous session records are skipped.

### herdr

Restores default and named sessions. Agent conversations inside panes use herdr's
native session recovery and require the relevant herdr integrations.

Each window reopens on the workspace it was showing, not the tab within it. The
workspace name comes from the saved window title, so `ui.window_title` must end in
`{workspace}`, as Herdr's default does. Before opening each window, the restore
connects to the server as a short-lived client through Herdr's stable client
protocol and selects that workspace, which sets where the next window opens without
moving windows already open. If the server is unreachable, or no single workspace
matches the title (one was renamed, closed or shares a name), the window opens on
Herdr's active workspace and the restore result records a warning. A window moved
with `herdr workspace focus` can keep its old title, so it reopens on that older
workspace.

Checkpoints preserve the running Herdr client's executable path, so custom builds
restore independently of shell aliases and the checkpoint service's `PATH`. If
the process executable cannot be read, the original invocation is retained (with
explicit relative paths made absolute). Older checkpoints containing only `herdr`
still use `PATH` until refreshed from the running clients.

### Shared-process terminals

Reliable window-to-agent matches take priority and retain their original layout.
When that association is ambiguous, Desktop Restore inventories the terminal's
foreground agent branches and saves recoverable sessions as a group. On restore,
each conversation opens once, using the group's saved window slots for best-effort
workspace and layout placement. Unique OpenCode window titles and Claude's explicit
local session-title metadata are matched to their original slots before assigning
any unmatched sessions. Claude activity indicators are ignored; ambiguous titles
and truncated Claude prefixes are not guessed. Claude title lookup reads at most
the last 1 MiB of its known session file, respects `CLAUDE_CONFIG_DIR`, and falls back to
approximate placement when title metadata is unavailable. Sessions already captured
through reliable matches are excluded from the fallback.

Claude Code and Codex still require current session-hook records; herdr uses its
named/default session. OpenCode 1 and 2 use their existing visible conversation
titles and version-specific session metadata. Titles must identify an exact
conversation, and all plausible clients must agree on its configuration and
supported launch options. Missing identities or conflicting options are reported
rather than replaced with the latest conversation.

The fallback requires one distinct terminal child/TTY per mapped window. Groups
with extra surfaces or unmapped windows remain unsupported. It runs during ordinary
snapshots and requires no title manipulation or launcher configuration changes.

## Saving and reboot coverage

The desktop is checked every 10 seconds and ordinary changes are saved after
20 seconds without changes. Hyprland window-close events trigger a prompt save,
without that debounce. The watcher reconnects if the event socket disappears and
keeps periodic polling as a fallback.

After login, the previous desktop's recovery target stays protected until either
you invoke restore or **ten minutes have elapsed since the first qualifying new
application window**. Merely booting, waiting, locking or unlocking does not start
the countdown. The watcher's initial window census is a baseline; subsequent open
events wake it promptly. Additional windows and watcher restarts do not reset an
armed deadline. The clock is independent of wall-clock adjustments and includes
time spent suspended.

A qualifying window is a new mapped, non-hidden, input-accepting application
window. Known shell/lock/screensaver windows, processes in systemd autostart units,
and recorded restore-generated windows are excluded. This is best-effort launch
detection: Hyprland does not identify manual versus scripted window creation, so
a script or agent opening a regular application can also start the timer. Windows
already present at the initial census do not count.

During the countdown, restore keeps newly opened windows and adds the missing
pre-reboot windows. If the countdown expires without a restore, the current
desktop replaces the old recovery target; old entries are not kept as pending
retries. A reboot before the countdown expires preserves the protected target.
Once recovery has been attempted or the countdown expires, the target follows
the current desktop, including intentional closes and closing the final window.
Failed explicit recovery entries remain pending for retry; successfully recovered
or already-open entries are fulfilled and are not reopened after you close them.
Shutdown teardown is excluded from close-event saves, including a short grace
period after the power-menu final save.

Setup integrates saving into the Omarchy system menu's Reboot and Shutdown actions.
It preserves custom entries and falls back to the original commands if the plugin
wrapper is missing.

| Reboot/shutdown path | What gets saved |
| --- | --- |
| System menu (Super+Escape or power key), or the plugin's power wrapper | The last automatic checkpoint is frozen **before windows close**, then a fresh save is attempted using cached agent metadata, with a **700 ms cutoff**. A busy watcher or failed capture retains the frozen fallback. Failure never blocks reboot or shutdown. |
| `omarchy-system reboot`, `shutdown` or `logout`, including the reboot prompt after `omarchy update` | The last automatic checkpoint is frozen **before windows close**, with no fresh save. A window opened or moved in the last 20 seconds may be missing or in its old place. |
| Direct `systemctl` calls | Best-effort late save, with the last autosave as fallback |
| Forced reboot, crash or power loss | Existing checkpoint only |

**Use the system menu for the most reliable save.** Omarchy has no shared
pre-shutdown hook covering every reboot path.

## Restore scheduling

Independent window classes restore concurrently, with up to eight classes active
at once. A slow or failed application can wait up to 15 seconds for its window
without holding up other active classes. Windows of the same class remain ordered
so generic startup titles, browser recovery and temporary placement rules cannot
mix up simultaneous launches. Completed launches are recorded immediately for
duplicate-free retries, even while another application is still pending.

When all tiled windows of a previously empty workspace have been restored, their
saved ordering is reconciled against the current tile slots. This corrects
left/right or top/bottom reversals caused by parallel startup, without waiting
for unrelated applications. Matching split arrangements can be reordered; exact
split ratios and different split-tree shapes are not reconstructed. Workspaces
with pre-existing tiles, moved windows, extra/missing tiles, groups or fullscreen
windows are left alone. Ordering preserves focus and suppresses cursor warping
within the compositor's atomic swap callback.

Desktop entries need an `Exec` command or D-Bus activation to be considered
launchers. Application IDs matching desktop-entry filenames take priority over
`StartupWMClass` aliases, then unique executable matches. Ambiguous aliases are
reported instead of choosing the first entry. Shared shell executables are not
used to infer a plugin launcher. Custom applications exposing their own app ID
can use their matching desktop launcher without application-specific restore code.

Standard Omarchy web-app launchers (`omarchy-launch-webapp <url>`) are also
matched by the URL-derived Chromium window class, so apps such as Discord do
not need `StartupWMClass` edits or title mappings. Inference covers default-profile
launches without extra flags; explicit desktop IDs and declared classes still
take priority. URLs that produce the same window identity are reported as
ambiguous. Unrecognized web-app windows never fall back to launching a generic
browser. Existing unresolved checkpoints are rechecked on restore.

### Apps without a unique application ID

For shared-process apps or other unidentified windows, add explicit launch mappings
to `${XDG_CONFIG_HOME:-~/.config}/desktop-restore/apps.json`. For example:

```json
[
  {
    "class": "org.quickshell",
    "title": "Stocks",
    "desktop_id": "io.github.dmitry-solomadin.omastocks"
  }
]
```

Find the class and title with `hyprctl clients -j`. The `desktop_id` is the
installed `.desktop` filename without its extension. Each mapping requires an
exact title and a case-insensitive class match; it takes priority over automatic
launcher discovery. Add another object for each app that needs a mapping.

Capture saves the resolved desktop launcher alongside the window layout. Restore
also re-resolves mapped and previously unresolved entries, so a new mapping can
repair an older checkpoint immediately. The launcher must still be installed;
missing launchers and conflicting mappings are reported. Mapping changes are read
on the next capture/restore, with no service restart required.

Mapped windows are matched and placed by class **and title**, so another window
from the same shell is not mistaken for the app. Use this for stable window titles;
document-dependent titles need their own matching entries. Generic `org.quickshell`
windows without a mapping remain unresolved instead of relaunching the entire shell.

## Limits

- **Desktop:** no process memory, running jobs, SSH connections, scrollback,
  unsaved buffers, exact tiling ratios or Hyprland groups. Other apps reopen
  through their desktop launchers and rely on their own document recovery.
- **Terminals:** no tabs/splits, external multiplexers or remote WezTerm domains.
  Normal terminal configuration applies; custom launch flags are not replayed.
  Foot server windows reopen as standalone Foot windows. Ambiguous shared-process
  windows use the agent-session fallback where possible; unmatched window-to-session
  placement remains approximate, and unidentified plain-shell slots cannot be recovered.
- **Agents:** visible local sessions only; no hidden tabs, background jobs or
  remote Codex/OpenCode servers. Supported model/profile/permission options and
  agent home paths are retained, not arbitrary arguments or environment variables.
  Remote, `--no-session` and custom-socket-only herdr clients are unsupported.
- **Browsers:** native session storage is required; private windows are unsupported.
  Multi-window placement is approximate, and profiles sharing a process may be
  indistinguishable. If a profile is already running, restore its missing windows
  through browser History.

## State and troubleshooting

State is stored in `${XDG_STATE_HOME:-~/.local/state}/desktop-restore/`.
`latest.json` is the rolling checkpoint, `shutdown.json` the final save, and
`restore.json` the recovery target protected until initial recovery or expiry of
the first-window grace period. Afterward, the rolling checkpoint and restore target
are synchronized. Files are private (`0600`) and include window titles, directories
and session IDs. Prompts, responses and credentials are not copied; browser tabs
remain in the browser's own storage.

Shared-process inventories are stored in the checkpoint's `agent_groups` field,
separately from window layout. Each group contains recoverable sessions and any
session-identification errors. A final shutdown save with unidentified agents keeps
the previous checkpoint; placement uncertainty alone does not prevent saving.

The last restore result, including skipped windows, errors and approximate-placement
warnings, is recorded in `last-result.json`.

### Optional diagnostics

Diagnostic tools are **disabled by default**. To enable them, set `diagnostics`
to the JSON boolean `true` in
`~/.config/desktop-restore/settings.json` (or
`$XDG_CONFIG_HOME/desktop-restore/settings.json`):

```json
{
  "diagnostics": true
}
```

Restart the checkpoint service after changing the setting:

```sh
systemctl --user restart omarchy-desktop-restore.service
```

Set the flag to `false` and restart to disable diagnostics. The setting is local
to your user and is not changed by plugin updates. When disabled, restores use
the normal launcher without a diagnostic supervisor, event-log writes, caller
inspection, or post-launch diagnostic polling. Checkpoints and `last-result.json`
remain available. Already-running Ghostty supervisors finish when their window
exits; changing the flag affects subsequent launches.

When enabled, every restore invocation is recorded in `restore-events.jsonl`: UTC timestamp,
run ID, shortcut/CLI source, parent-process IDs/names, checkpoint timestamp, per-window
outcomes and total duration. Busy/rejected invocations and failures are logged too.
The source tag identifies the shortcut command versus a normal CLI invocation; it
does not prove a physical keypress. Logs do not collect keystrokes, process argument
lists or environments. Watcher starts and unlocks do not invoke restoration.
At 4 MiB the log is renamed to `restore-events.jsonl.1`, replacing the previous one, so
the two together stay under about 8 MiB.
The same log records `recovery_timer_started` with the triggering window's class,
address and PID, and `recovery_timer_expired` when the current desktop takes over.
The deadline and initial window census are persisted in `instance.json`.

Newly restored windows also carry a diagnostic ID, executable path and process
start ticks. The checkpoint service observes them for two minutes, on its normal
polls (at most ten seconds apart) and window events. `restored_window_observed`
records changes in window presence and process liveness; process start ticks
prevent a reused PID from looking like a surviving application. Window disappearance
alone is not classified as a crash. After a disappearance, the service checks the
current boot's journal for matching core-dump metadata, allowing another thirty
seconds for delayed reports. `restored_process_coredump` includes the signal,
executable and core-file path when available. Its run ID matches the diagnostic
ID in the original `window_restored` event. The event log does not copy terminal
output, core contents or process arguments. Journal access failures or an absent core report
do not establish a clean exit. This is diagnostic observation, not automatic retry.

For a reported crash, inspect the recorded PID with `coredumpctl info <PID>`.
The core itself remains managed by systemd's normal retention policy.

**Ghostty-specific crash diagnostics:** restored Ghostty windows are launched
through a small supervisor that enables native stderr logging (`GHOSTTY_LOG=stderr`).
Each attempt has a private `ghostty-diagnostics/<attempt>/` directory in the state
directory, linked from `ghostty_diagnostics_started` and `window_restored` events:

- `runtime.log`: timestamped chunks of Ghostty's own messages, including startup,
  renderer and I/O backend diagnostics, warnings and errors. The file is capped
  at 4 MiB, keeping recent output when it fills. Logging lasts until Ghostty exits.
- `metadata.json`: Ghostty's full `+version` build details, executable ELF build ID
  when `readelf` is available, herdr version, kernel and boot ID, PID, and the exact
  exit code or signal (such as `SIGSEGV`). It also records the executable SHA-256
  and the outcome of automatic crash-report collection.
- `crash.txt`: on a fatal crash signal, a bounded GDB report containing thread
  backtraces (without argument values or locals), registers, the instruction/source
  location when resolvable, nearby disassembly, and loaded-library mappings.
  This requires `gdb`, `coredumpctl`, and a readable systemd core. The supervisor
  allows thirty seconds for the core journal record and sixty seconds for GDB;
  the report is capped at 2 MiB. Missing tools/cores, timeouts, and truncated
  reports are recorded in `metadata.json`. Normal exits and ordinary termination
  signals do not start a debugger. Collection also works before a window maps
  and after the watcher's two-minute observation period.

One private copy of each distinct Ghostty executable is retained under
`ghostty-diagnostics/binaries/<sha256>/ghostty`, shared across attempts. This lets
GDB use the exact crashing executable after a package upgrade. Arch's Ghostty
binary currently takes about 30 MiB per version; archival failure does not block
launching. Each launch keeps the 20 most recent attempts, plus any whose Ghostty is
still running, and deletes older attempts and the executables only they used. GDB uses installed debug symbols and may fetch matching symbols from
`DEBUGINFOD_URLS` (default: `https://debuginfod.archlinux.org`). Its startup scripts
and executable auto-load scripts are disabled.

An executable copy does **not** replace debug symbols: stripped builds can still
produce unnamed frames. Naming those functions requires a matching debug-symbol
package or an unstripped build. The saved build ID identifies which symbols are
needed. Reports omit GDB's startup banner, which can contain the original command
line; core extraction remains managed by `coredumpctl`.

These are native application logs, so they can include paths and other details
Ghostty chooses to print; the terminal's PTY/conversation stream is not captured.
Release Ghostty builds compile out debug-level messages: enabling stderr preserves
the available info/warning/error messages, not a full terminal-parser trace.
Attempt directories are retained for later comparison. The supervisor also
records failures before a window maps, which window-only observation cannot see.
The event log and the number of attempt directories have no automatic retention
limit. Enabled Ghostty diagnostics use one Python supervisor per restored Ghostty
window for its lifetime. Post-launch observation stops querying the compositor
once all observation periods have expired.

For background-service diagnostics:

```sh
systemctl --user status omarchy-desktop-restore.service
journalctl --user -u omarchy-desktop-restore.service
```

## Remove

```sh
omarchy plugin remove io.github.dmitry-solomadin.desktop-restore
```

Automatically removes everything installed or generated by Desktop Restore,
including services, hooks, shortcuts, menu entries, checkpoints, caches and backups.
Your answer about agent hooks is forgotten too, so installing again asks again.

## License

Licensed under [MIT](LICENSE).
