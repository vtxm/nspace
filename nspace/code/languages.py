"""Pluggable languages. A language plugin (nspace/plugins/lang_java.py, lang_kotlin.py, or a user plugin)
registers a LanguageSpec:

    ctx.service.code.register_language(LanguageSpec(
        name="java", extensions=(".java",), language_id="java",
        tree_sitter=("tree_sitter_java", "language"),        # symbols for the shared index (optional)
        server=launcher,                                     # (root, data_dir) -> ServerLaunch | None (optional)
        title="Eclipse JDT LS",                              # what the user picks in Settings -> Languages
    ), owner=ctx.name)

Several plugins may serve one language (two Java servers, a custom one from the config: lang_custom): each is a
provider, and one is active - the user's choice (Settings -> Languages, kept in <data>/languages.json; or
[code.languages] java = "<provider>" in the config), else the first registered. The index's grammar comes from the
active provider, or from another one when the active one has none.

Without a server the language still gets the index (tree-sitter symbols, trigram text) and rg fallback.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class ServerLaunch:
    command: list[str]
    env: dict = field(default_factory=dict)
    init_options: dict = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    cwd: str | None = None


@dataclass
class LanguageSpec:
    name: str
    extensions: tuple[str, ...]
    language_id: str = ""
    tree_sitter: tuple[str, str] | None = None
    server: Callable[[str, str], ServerLaunch | None] | None = None
    owner: str = ""
    title: str = ""

    def __post_init__(self):
        self.language_id = self.language_id or self.name
        self.extensions = tuple(e.lower() for e in self.extensions)


class Registry:
    def __init__(self):
        self.providers: dict[str, list[LanguageSpec]] = {}
        self.choice: dict[str, str] = {}          # language -> the owner the user picked
        self.on_change: Callable[[str], None] | None = None   # a language's active provider changed

    # ------------------------------------------------------------------ providers
    def register(self, spec: LanguageSpec, owner: str = "") -> None:
        spec.owner = owner or spec.owner
        before = self.active(spec.name)
        lst = [s for s in self.providers.get(spec.name, []) if s.owner != spec.owner]
        lst.append(spec)
        self.providers[spec.name] = lst
        self._changed(spec.name, before)

    def unregister_owner(self, owner: str) -> None:
        for name in list(self.providers):
            before = self.active(name)
            self.providers[name] = [s for s in self.providers[name] if s.owner != owner]
            if not self.providers[name]:
                del self.providers[name]
            self._changed(name, before)

    def active(self, name: str) -> LanguageSpec | None:
        lst = self.providers.get(name) or []
        want = self.choice.get(name)
        chosen = next((s for s in lst if s.owner == want), None)
        if chosen:
            return chosen
        # no choice: the plugin registered last (a user's plugin overrides a built-in one, as before), a plugin's own
        # server before a custom one (custom: ones are picked explicitly)
        return next((s for s in reversed(lst) if not s.owner.startswith("custom:")), None) or (lst[-1] if lst else None)

    def choose(self, name: str, owner: str | None) -> None:
        before = self.active(name)
        if owner:
            self.choice[name] = owner
        else:
            self.choice.pop(name, None)
        self._changed(name, before)

    def _changed(self, name: str, before: LanguageSpec | None) -> None:
        after = self.active(name)
        if self.on_change and before is not after and before is not None:
            try:
                self.on_change(name)
            except Exception:  # noqa: BLE001
                pass

    @property
    def languages(self) -> dict[str, LanguageSpec]:
        """The active provider of each language."""
        return {n: s for n in self.providers if (s := self.active(n))}

    # ------------------------------------------------------------------ lookups
    def for_path(self, path: str) -> LanguageSpec | None:
        low = path.lower()
        for spec in self.languages.values():
            if low.endswith(spec.extensions):
                return spec
        return None

    def grammars(self) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        for name, lst in self.providers.items():
            act = self.active(name)
            ts = (act.tree_sitter if act else None) or next((s.tree_sitter for s in lst if s.tree_sitter), None)
            if ts:
                for spec in lst:
                    for ext in spec.extensions:
                        out.setdefault(ext, ts)
        return out

    def info(self) -> list[dict]:
        """Settings -> Languages: each language with its providers and the active one."""
        out = []
        for name in sorted(self.providers):
            act = self.active(name)
            out.append({"name": name, "active": act.owner if act else None, "chosen": self.choice.get(name),
                        "providers": [{"owner": s.owner, "title": s.title or s.owner, "lsp": s.server is not None,
                                       "tree_sitter": bool(s.tree_sitter), "extensions": list(s.extensions)}
                                      for s in self.providers[name]]})
        return out
