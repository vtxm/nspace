"""Secrets for the agent: names and status only, and asking the user for one in the IDE. The agent never gets a value
and never passes one: the user types it in the IDE dialog or `nspace secret set NAME` (see nspace/secrets.py)."""
from __future__ import annotations

NAME = "secrets"
DESCRIPTION = "Plugins' secrets: which are needed / set (never the values), asking the user for one"
MODES = ("full", "collector")
DEFAULTS = {"where": "any"}


def setup(ctx):
    s = ctx.service

    @ctx.tool("secrets_list", "The secrets plugins declare and the stored ones: name, title, set or missing, which "
              "plugins use it. Values are never shown: a plugin reads its own through ctx.secrets.get(name).")
    async def secrets_list(args, call):
        return {"secrets": [{k: r[k] for k in ("name", "title", "set", "plugins", "optional", "help", "url")}
                            for r in s.secrets_status()],
                "how": "A plugin declares SECRETS = {'name': {'title', 'help', 'url'}} and reads ctx.secrets.get('name'); "
                       "the user is asked in the IDE on the plugin's first start. Never ask the user to paste a secret "
                       "into the chat: use secret_ask."}

    @ctx.tool("secret_ask", "Ask the user to enter a secret (an API token) in the IDE: a dialog with a password field. "
              "Use it instead of asking for a token in the chat. The value goes to the encrypted store, not to you.",
              {"name": {"type": "string", "description": "e.g. teamcity.token (lowercase, digits, . _ -)"},
               "title": {"type": "string", "description": "what it is, for the user: 'TeamCity access token'"},
               "help": {"type": "string", "description": "where to get it, what rights it needs"},
               "url": {"type": "string", "description": "a page where the user creates it"}}, required=["name", "title"])
    async def secret_ask(args, call):
        from nspace.secrets import check_name
        name = check_name(args["name"])
        if s.secrets.has(name):
            return {"name": name, "set": True, "note": "already set; a plugin that declares it can read it"}
        s.secret_asks[name] = {"title": args.get("title") or name, "help": args.get("help", ""),
                               "url": args.get("url", ""), "optional": False}
        await s.secrets_announce("the agent asks for it")
        return {"name": name, "set": False, "note": "the user is asked in the IDE; secrets_list shows when it is set"}
