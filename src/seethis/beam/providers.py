"""Provider registry. Each entry is (kind, module, class); modules are imported
lazily so a provider whose module is missing or broken shows up as a
discovery error instead of breaking `seethis list` for everyone.

To add a provider: put the class in its module and add a line below.
"""
from __future__ import annotations

import importlib
import sys

from .target import Target

REGISTRY: list[tuple[str, str, str]] = [
    ("session", "seethis.session", "SessionProvider"),
    ("term", "seethis.beam.term_provider", "TermProvider"),
    ("chrome-carry", "seethis.adapters.chrome", "ChromeCarryProvider"),
    ("game", "seethis.adapters.games", "GameProvider"),
    # last: claims whatever user process trees the others did not
    ("tree", "seethis.beam.tree", "TreeProvider"),
]

_cache: dict[str, object] = {}


def get(kind: str):
    """The provider instance for kind. Raises KeyError / ImportError."""
    if kind in _cache:
        return _cache[kind]
    for k, mod, cls in REGISTRY:
        if k == kind:
            p = getattr(importlib.import_module(mod), cls)()
            _cache[kind] = p
            return p
    raise KeyError(f"no provider for kind {kind!r}")


def all_providers(errors: list[str] | None = None) -> list:
    out = []
    for k, _, _ in REGISTRY:
        try:
            out.append(get(k))
        except ModuleNotFoundError as e:
            mod = next(m for kk, m, _ in REGISTRY if kk == k)
            if e.name and mod.startswith(e.name):
                continue  # provider module not built yet
            if errors is not None:
                errors.append(f"{k}: missing module {e.name}")
        except Exception as e:  # a broken provider must not hide the others
            if errors is not None:
                errors.append(f"{k}: {type(e).__name__}: {e}")
    return out


def discover(errors: list[str] | None = None) -> list[Target]:
    """Everything every provider sees. Pids claimed by an earlier provider are
    passed to later ones via `claimed` (tree uses it to skip them)."""
    targets: list[Target] = []
    claimed: set[int] = set()
    for p in all_providers(errors):
        try:
            if hasattr(p, "set_claimed"):
                p.set_claimed(claimed)
            found = p.discover()
        except Exception as e:
            if errors is not None:
                errors.append(f"{getattr(p, 'kind', '?')}: discover failed: {type(e).__name__}: {e}")
            continue
        for t in found:
            targets.append(t)
            for pid in t.meta.get("pids", []) or ([t.root_pid] if t.root_pid else []):
                claimed.add(pid)
    return targets


if __name__ == "__main__":
    errs: list[str] = []
    for t in discover(errs):
        print(t.kind, t.id, t.movable, t.title, t.why_not)
    for e in errs:
        print("error:", e, file=sys.stderr)
