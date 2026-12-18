"""Custom language servers without writing a plugin: from Settings -> Languages in the IDE (kept in
<data>/languages.json) or from the config:

    [[plugins.lang_custom.servers]]
    id = "jdtls-nightly"                  # the provider's name (Settings -> Languages shows it)
    title = "JDT LS nightly"
    language = "java"                     # a language another plugin serves too: the user picks one of them
    extensions = [".java"]
    command = ["C:/tools/jdtls-nightly/bin/jdtls.bat"]
    env = { JAVA_HOME = "C:/jdk-25" }     # optional
    settings = {}                         # optional: workspace/configuration answers
    init_options = {}                     # optional: initializationOptions
    tree_sitter = ["tree_sitter_java", "language"]   # optional: symbols for the index (else another provider's)

`{root}` in the command / env is the project's folder, `{data}` a folder of its own for the server's data.
"""
from __future__ import annotations

import os

from nspace.code.languages import LanguageSpec, ServerLaunch

NAME = "lang_custom"
DESCRIPTION = "Language servers added in the settings or the config (no plugin to write)"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "servers": []}


def provider_id(server: dict) -> str:
    return f"custom:{server['id']}"


def setup(ctx):
    servers = list(ctx.config.get("servers") or []) + ctx.service.custom_servers()
    owners = []
    for sv in servers:
        try:
            sid, lang, cmd = sv["id"], sv["language"], list(sv["command"])
        except (KeyError, TypeError):
            ctx.log.warning("a custom language server needs id, language, command: %r", sv)
            continue
        exts = tuple(sv.get("extensions") or ())
        if not exts:
            same = ctx.service.languages.providers.get(lang) or []
            exts = same[0].extensions if same else (f".{lang}",)

        def launch(root: str, data_dir: str, cmd=cmd, sv=sv) -> ServerLaunch | None:
            sub = lambda x: x.replace("{root}", root).replace("{data}", data_dir) if isinstance(x, str) else x  # noqa: E731
            exe = sub(cmd[0])
            if not os.path.isabs(exe):
                import shutil
                exe = shutil.which(exe) or exe
            return ServerLaunch([exe, *map(sub, cmd[1:])], env={k: sub(v) for k, v in (sv.get("env") or {}).items()},
                                init_options=sv.get("init_options") or {}, settings=sv.get("settings") or {})

        ts = tuple(sv["tree_sitter"]) if sv.get("tree_sitter") else None
        owner = provider_id(sv)
        ctx.service.languages.register(LanguageSpec(lang, exts, sv.get("language_id") or lang, ts, launch,
                                                    title=sv.get("title") or sid), owner)
        owners.append(owner)

    def unload():
        for o in owners:
            ctx.service.languages.unregister_owner(o)
    ctx.on_unload(unload)
