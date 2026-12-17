"""Pluggable languages. A language plugin (nspace/plugins/lang_java.py, lang_kotlin.py, or a user plugin)
registers a LanguageSpec:

    ctx.service.code.register_language(LanguageSpec(
        name="java", extensions=(".java",), language_id="java",
        tree_sitter=("tree_sitter_java", "language"),        # symbols for the shared index (optional)
        server=launcher,                                     # (root, data_dir) -> ServerLaunch | None (optional)
    ), owner=ctx.name)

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

    def __post_init__(self):
        self.language_id = self.language_id or self.name
        self.extensions = tuple(e.lower() for e in self.extensions)


class Registry:
    def __init__(self):
        self.languages: dict[str, LanguageSpec] = {}

    def register(self, spec: LanguageSpec, owner: str = "") -> None:
        spec.owner = owner or spec.owner
        self.languages[spec.name] = spec

    def unregister_owner(self, owner: str) -> None:
        for k in [k for k, v in self.languages.items() if v.owner == owner]:
            del self.languages[k]

    def for_path(self, path: str) -> LanguageSpec | None:
        low = path.lower()
        for spec in self.languages.values():
            if low.endswith(spec.extensions):
                return spec
        return None

    def grammars(self) -> dict[str, tuple[str, str]]:
        return {ext: spec.tree_sitter for spec in self.languages.values() if spec.tree_sitter for ext in spec.extensions}
