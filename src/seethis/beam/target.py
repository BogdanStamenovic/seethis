"""The contract between beam-core and the providers (docs/BEAM.md).

A Provider finds things on this machine that could be moved (discover) and
helps the generic CRIU mover around the freeze. Providers that do not use
CRIU (chrome-carry) set `criu = False` and implement send/receive instead.

Everything in Target.meta must be JSON-serializable: it is sent to B.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class Target:
    kind: str              # session | term | tree | chrome-carry | ...
    id: str                # stable id shown in the picker, unique on this machine ("kind:something")
    title: str             # what the user sees
    detail: str            # extra line (cmd, tabs, size)
    movable: bool
    why_not: str = ""      # when not movable: one readable sentence, plus what to do instead
    root_pid: int | None = None
    criu_dump_args: list[str] = field(default_factory=list)
    criu_restore_args: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)   # kind-specific, sent to B as JSON

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Target":
        return cls(**d)


@runtime_checkable
class Provider(Protocol):
    """A CRIU provider. All hooks except discover may be no-ops.

    Order of calls for one move (A = here, B = destination):
      A: discover() -> user picks t -> pre_dump(t) -> [core: freeze, dump, stream]
      B: prepare_restore(t.meta) -> [core: criu restore] -> post_restore(t.meta, pid)
      A: on any failure after pre_dump: abort(t) (core has already restored A's copy
         from the local image if the tree was frozen/killed; abort undoes pre_dump).

    prepare_restore returns a dict, all keys optional:
      {"restore_args": [...],   extra criu restore args
       "env": {...},             extra env for criu restore (e.g. for action scripts)
       "netns": "/run/netns/X",  restore inside this net namespace (core nsenters it)
       "binds": [[src, dst]],    extra bind mounts inside the restore mount ns
       "hide": [path, ...]}      paths to cover with an empty tmpfs in the restore mount ns
    """

    kind: str
    criu: bool  # True: the generic CRIU mover moves it

    def discover(self) -> list[Target]: ...
    def pre_dump(self, t: Target) -> None: ...
    def prepare_restore(self, meta: dict) -> dict: ...
    def post_restore(self, meta: dict, pid: int) -> None: ...
    def abort(self, t: Target) -> None: ...


class Channel(Protocol):
    """What a non-CRIU provider gets to talk to its peer on B: an encrypted,
    ordered, reliable message pipe. send_json/recv_json for control,
    send_dir/recv_dir for a directory tree (zstd + ChaCha20-Poly1305)."""

    def send_json(self, obj: Any) -> None: ...
    def recv_json(self) -> Any: ...
    def send_dir(self, path: str) -> int: ...      # returns bytes on the wire
    def recv_dir(self, path: str) -> int: ...


class CarryProvider(Protocol):
    """A provider that moves its thing itself (criu = False), e.g. chrome-carry.
    send runs on A, receive on B; each gets the same Channel pair. Both raise on
    failure; send must leave A's original running (or restartable) if the
    move fails, since core cannot restore it from a CRIU image."""

    kind: str
    criu: bool  # False

    def discover(self) -> list[Target]: ...
    def send(self, t: Target, channel: Channel) -> None: ...
    def receive(self, meta: dict, channel: Channel) -> None: ...
    def abort(self, t: Target) -> None: ...


class BaseProvider:
    """Convenience base with no-op hooks."""

    kind = "?"
    criu = True

    def discover(self) -> list[Target]:
        return []

    def pre_dump(self, t: Target) -> None:
        pass

    def prepare_restore(self, meta: dict) -> dict:
        return {}

    def post_restore(self, meta: dict, pid: int) -> None:
        pass

    def abort(self, t: Target) -> None:
        pass

    # optional hooks (core calls them only if present)
    def post_send(self, t: Target) -> None:
        """On A, after B confirmed the restore and A's copy is killed."""

    def failed_restore(self, meta: dict) -> None:
        """On B, when the restore failed (before A rolls back)."""

    # def verify_restore(self, meta: dict, pid: int) -> None:
    #     On B after post_restore; raise if the app is not healthy. Core then kills B's copy, calls
    #     failed_restore, and A thaws its frozen original and retries with a fresh dump (SEETHIS_ATTEMPTS, 3).
    #     Not defined here on purpose: core calls it only when a provider defines it.

    # meta keys core understands (all optional):
    #   pids           [int]   the whole tree (tree/session discovery and the "claimed" set)
    #   netns_path     str     criu dump runs inside this netns (nsenter --net); "own netns" is then expected
    #   carry_dirs     [str]   directories shipped whole in the freeze payload, placed at the same path on B
    #                          (B's old copy renamed to NAME.seethis-bak-ID)
    #   carry_exclude  [glob]  basenames skipped inside carry_dirs ("Cache", "Code Cache", "GPUCache")
    #   provider_dirs  [str]   dirs prepare_restore creates itself; core does not mkdir them on B
    #   rollback       "thaw"|"restore"  how A puts the tree back after a failed move. Default thaw: it always
    #                          survives, TCP connections may reconnect. restore: kill + local criu restore keeps
    #                          connections but loses the program if the image is unrestorable (opt-in)
    #   hint           str     printed after a successful send ("attach there with ...")
    # pre_dump may write into t.meta: B receives the meta as of each freeze.
