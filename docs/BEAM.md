# seethis beam: design and work split (2026-12-21)

Goal (Bogdan, 2026-12-21 03:24 CET): `seethis send <ip>` asks interactively what to send (list or
type-to-search), sends it, and it keeps running on the other machine. Tested on real software:
Chrome with a video playing, Chrome with a half-filled form, games, terminals, CLI programs.
Machines: archserver (A, RTX 4060, headless, kernel 7.3.4) and the laptop `arch` (Intel iGPU, GNOME
seat session, kernel 7.3.8, LAN 192.168.1.122 / tailscale 100.103.46.118). Both have criu 4.3.1,
Chrome, seethis via ownbox, passwordless sudo. Both directions must work.

## User-facing commands

```
seethis send HOST [QUERY] [--pick N] [--yes] [--dry-run]   pick and move something to HOST
seethis list [--json]                                     what is movable here, and how
seethis run [--gui] [--name N] -- CMD...                  start CMD inside a movable session
seethis view [ID]                                         open a viewer on a GUI session here
seethis sessions                                          sessions on this machine
seethis receive ...                                       internal: run on B over ssh
```

HOST is an IP, a hostname or an ssh alias. **ssh is the pairing**: control goes over
`ssh HOST seethis receive ...` (needs key auth, `sudo -n` and seethis on B). The data stream is a
direct TCP connection, encrypted with a fresh per-move ChaCha20-Poly1305 key sent over that ssh
channel, then zstd. Unknown host keys: `StrictHostKeyChecking=accept-new`, and the fingerprint is printed.

## Kinds of things that can be moved (the picker shows all; unmovable ones say why)

| kind | what | how |
|---|---|---|
| `session` | anything started with `seethis run` (GUI or not) | CRIU of the whole session tree including its netns, IPC ns and its Xvnc display |
| `term` | a shell under a seethis/tmux holder | CRIU of holder+children (spike 4) |
| `tree` | any other process tree of the user that has no display/GPU/external sockets | CRIU; blockers checked first and reported |
| `chrome-carry` | a normal Chrome on the real desktop | graceful close, profile + keyring secret carry, session restore, then DevTools restore of video time/play state, form fields, scroll |
| `cuda` | a CUDA process | only to a box with NVIDIA (not the laptop): say so |
| unmovable | e.g. an app on the real Wayland display with the GPU | listed with the reason and "relaunch under `seethis run`" |

## Modules (who owns what)

| module | owner (worker) | files |
|---|---|---|
| transport, staging, restore-side mount ns, CRIU move, picker, send/receive/list CLI | beam-core | `src/seethis/beam/*.py`, `bin/seethis` dispatch |
| movable session runtime (netns+NAT, IPC ns, subreaper, Xvnc, viewer) | session | `src/seethis/session.py`, `src/seethis/viewer.py` |
| Chrome in a session + chrome-carry adapter | chrome | `src/seethis/adapters/chrome.py`, `tests/e2e/chrome_*` |
| games, audio (stretch), e2e suite both directions | games-e2e | `tests/e2e/*`, `src/seethis/adapters/*` for any game-specific needs |

### Contract between beam-core and the rest (beam-core publishes the code within the first hour)

`src/seethis/beam/target.py`:

```python
@dataclass
class Target:
    kind: str              # session | term | tree | chrome-carry | ...
    id: str                # stable id shown in the picker
    title: str             # what the user sees
    detail: str            # extra line (cmd, tabs, size)
    movable: bool
    why_not: str = ""      # when not movable
    root_pid: int | None = None
    criu_dump_args: list[str] = field(default_factory=list)
    criu_restore_args: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)   # kind-specific, sent to B as JSON

class Provider(Protocol):
    kind: str
    def discover(self) -> list[Target]: ...
    def pre_dump(self, t: Target) -> None: ...          # on A, before freeze (detach viewers, ...)
    def prepare_restore(self, meta: dict) -> dict: ...  # on B, before criu restore (netns plumbing); returns extra restore args/env
    def post_restore(self, meta: dict, pid: int) -> None: ...  # on B, after (NAT, port forward, open viewer)
    def abort(self, t: Target) -> None: ...             # on A, if the move fails: thaw / resume locally
```

Non-CRIU providers (chrome-carry) instead implement `send(t, channel)` / `receive(meta, channel)`.
Providers register in `src/seethis/beam/providers.py`.

**Failure rule:** if anything fails after the freeze, A restores its own copy locally (the image is kept
until B confirms it is running). Nothing gets lost in a failed move. Tested on purpose.

## Testing rule

Every claim is checked by a program, not by eye: state before == state after (video `currentTime`
advanced and playing, form field values equal, JS heap token equal, game score/level equal, terminal
partial line, TCP continuity). Both directions, archserver -> laptop and laptop -> archserver. Numbers go
into the README.

## Constraints known in advance (from the spikes, see spike/*/NOTES.md)

- Chrome under CRIU: `--no-sandbox`, no GPU, own netns + IPC ns, crashpad reparented (subreaper),
  `--file-locks`, `--ghost-limit 64M`, TMPDIR in the session dir.
- No `/dev/dri` fds in a dumped tree: hide `/dev/dri` (mount ns) so Mesa uses llvmpipe.
- pty index collision: restore with a private devpts instance.
- Library mismatch: hash mapped files against B, pre-stage differing ones, bind-mount in a private mount ns.
- Restored PIDs must be free on B.
- Disk is tight (/ 6.8G free, /mnt/offload 11G): images in tmpfs/RAM, delete after.
