"""TLA+ tools (tla2tools.jar): SANY checks a spec when it is saved - its errors and warnings go to the editor as any
language server's (the underlines, the status line's count, F2) - and TLC model-checks it in the TLC panel (both
modes), its output streamed in, the places it names (line, col of module) clickable.

Found by itself: [plugins.tla] jar, else $TLA2TOOLS_JAR, else <nspace data>/lsp/tla/tla2tools.jar (scripts/setup_lsp.py
puts it there, with a JDK when there is no Java), else the VS Code TLA+ extension's copy. Java: [plugins.tla] java,
else $JAVA_HOME, else the JDK of setup_lsp, else java on PATH.

TLC's model: <Spec>.cfg next to the spec (or the .cfg given); its state files go to nspace's cache, not the project.
rpc: check {file} -> {items, ok}; tlc {file, cfg?} -> {id, dir}; stop {id}; status {} -> {jar, java}.
The window gets tlc.out {id, text} and tlc.exit {id, code, summary}. Tools: tla_check, tla_tlc (for the agent).
"""
from __future__ import annotations

import asyncio
import glob
import hashlib
import os
import re
import shutil
import subprocess
import uuid

from nspace import paths

NAME = "tla"
DESCRIPTION = "TLA+: SANY checks a spec on save (its errors in the editor), TLC model-checks it (the TLC panel)"
MODES = ("full", "collector")
DEFAULTS = {"jar": "", "java": "", "check_on_save": True, "workers": "auto", "tlc_args": []}
SETUP = "python scripts/setup_lsp.py --only tla"

LOC = re.compile(r"line (\d+), col(?:umn)? (\d+)(?: to line (\d+), col(?:umn)? (\d+))? of module (\w+)")
ENCOUNTERED = re.compile(r'Encountered "(.*?)" at line (\d+), column (\d+)')
LEXICAL = re.compile(r"Lexical error at line (\d+), column (\d+)\.\s*(.*)")
MISSING = re.compile(r"Cannot find source file for module (\w+)|Could not find module (\w+)|File name '(\w+)' does not match")


def find_jar(cfg: dict) -> str | None:
    for c in (cfg.get("jar"), os.environ.get("TLA2TOOLS_JAR"), str(paths.data_dir() / "lsp" / "tla" / "tla2tools.jar")):
        if c and os.path.isfile(os.path.expanduser(c)):
            return os.path.expanduser(c)
    for ext in ("~/.vscode/extensions", "~/.vscode-oss/extensions", "~/.cursor/extensions"):
        hits = sorted(glob.glob(os.path.join(os.path.expanduser(ext), "*tlaplus*", "tools", "tla2tools.jar")))
        if hits:
            return hits[-1]
    return None


def find_java(cfg: dict) -> str | None:
    exe = "java.exe" if os.name == "nt" else "java"
    for c in (cfg.get("java"), os.path.join(os.environ.get("JAVA_HOME", ""), "bin", exe) if os.environ.get("JAVA_HOME") else "",
              str(paths.data_dir() / "lsp" / "jdk" / "bin" / exe)):
        if c and os.path.isfile(c):
            return c
    return shutil.which("java")


def module_path(directory: str, module: str) -> str | None:
    p = os.path.join(directory, f"{module}.tla")
    return p if os.path.isfile(p) else None


def parse_sany(out: str, file: str) -> dict[str, list[dict]]:
    """SANY's output -> {path: diagnostics}: the semantic errors and warnings with their ranges, parse and lexical
    errors at their place; a failure without a place on the spec's first line. Modules outside the spec's folder (the
    standard ones) are left out."""
    d = os.path.dirname(os.path.abspath(file))
    me = os.path.abspath(file)
    res: dict[str, list[dict]] = {}

    def add(path, line, col, end_line, end_col, sev, msg):
        res.setdefault(path, []).append({"line": line, "col": col, "end_line": end_line, "end_col": end_col,
                                         "severity": sev, "message": msg.strip(), "source": "SANY", "code": None})
    lines = out.replace("\r\n", "\n").split("\n")
    sev = "error"
    parsing = me
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("Parsing file "):
            parsing = os.path.abspath(ln[len("Parsing file "):].split(" (")[0].strip())
        if "*** Errors" in ln or ln.startswith("Semantic errors"):
            sev = "error"
        elif "*** Warnings" in ln:
            sev = "warning"
        m = LOC.search(ln)
        if m and not ln.lstrip().startswith(("State", "Error:")):
            msg, j = [], i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            while j < len(lines) and lines[j].strip() and not LOC.search(lines[j]) and not lines[j].startswith("***"):
                msg.append(lines[j].strip())
                j += 1
            path = module_path(d, m.group(5))
            if path:
                l1, c1 = int(m.group(1)), int(m.group(2))
                add(path, l1, c1, int(m.group(3) or l1), int(m.group(4) or c1) + 1, sev, " ".join(msg) or ln)
            i = j
            continue
        m = ENCOUNTERED.search(ln) or LEXICAL.search(ln)
        if m:
            if m.re is ENCOUNTERED:
                l1, c1 = int(m.group(2)), int(m.group(3))
                msg = [ln.strip()]
                if i and lines[i - 1].startswith("Was expecting"):        # SANY says it the line before
                    msg.insert(0, lines[i - 1].strip())
                j = i + 1
                while j < len(lines) and lines[j].strip() and "stack trace" not in lines[j]:
                    msg.append(lines[j].strip())
                    j += 1
                add(parsing, l1, c1, l1, c1 + max(1, len(m.group(1))), "error", " ".join(msg))
            else:
                l1, c1 = int(m.group(1)), int(m.group(2))
                add(parsing, l1, c1, l1, c1 + 1, "error", f"Lexical error: {m.group(3)}")
        m = MISSING.search(ln)
        if m:
            add(me, 1, 1, 1, 2, "error", ln.strip())
        i += 1
    if not any(x["severity"] == "error" for v in res.values() for x in v) and \
            re.search(r"Fatal errors|\*\*\*Parse Error\*\*\*|Could not parse", out):
        first = next((x for x in lines if x.strip() and ("rror" in x or "Fatal" in x)), "SANY could not parse the spec")
        add(me, 1, 1, 1, 2, "error", first)
    return {p: v for p, v in res.items() if os.path.dirname(p) == d}


def summary(out: str) -> dict:
    """TLC's verdict from its output: ok / violated / deadlock / error, the message, the state counts."""
    s: dict = {"result": "unknown"}
    m = re.search(r"(\d[\d,]*) states generated, (\d[\d,]*) distinct states found", out)
    if m:
        s.update(generated=int(m.group(1).replace(",", "")), distinct=int(m.group(2).replace(",", "")))
    if "No error has been found" in out:
        s.update(result="ok", message="No error has been found")
    elif m2 := re.search(r"Error: (Invariant \w+ is violated\.?|Temporal properties were violated\.?|Action property \w+ is violated\.?)", out):
        s.update(result="violated", message=m2.group(1))
    elif "Deadlock reached" in out:
        s.update(result="deadlock", message="Deadlock reached")
    elif m3 := re.search(r"(?m)^Error: (.+)$", out):
        s.update(result="error", message=m3.group(1))
    return s


def setup(ctx):
    cfg = ctx.config
    procs: dict[str, asyncio.subprocess.Process] = {}
    published: dict[str, set[str]] = {}          # spec -> the files it reported problems in (cleared next time)
    busy: dict[str, asyncio.Lock] = {}
    code = getattr(ctx.service, "code", None)

    def tools() -> tuple[str, str]:
        jar, java = find_jar(cfg), find_java(cfg)
        if not jar:
            raise RuntimeError(f"no tla2tools.jar: run `{SETUP}` (or set [plugins.tla] jar)")
        if not java:
            raise RuntimeError(f"no Java: run `{SETUP}` (it installs a JDK), or set [plugins.tla] java")
        return java, jar

    async def check(file: str) -> dict:
        file = os.path.abspath(file)
        java, jar = tools()
        lock = busy.setdefault(file, asyncio.Lock())
        async with lock:
            rc, out, err = await ctx.run([java, "-cp", jar, "tla2sany.SANY", file], timeout=120, cwd=os.path.dirname(file))
            found = parse_sany(out + "\n" + err, file)
            if rc and not found:
                found = {file: [{"line": 1, "col": 1, "end_line": 1, "end_col": 2, "severity": "error", "source": "SANY",
                                 "code": None, "message": (err or out).strip().splitlines()[-1] if (err or out).strip() else f"SANY exit {rc}"}]}
            if code is not None:
                for p in (published.get(file, set()) | {file}) - set(found):
                    await code.publish_diagnostics(p, "SANY", [])
                for p, items in found.items():
                    await code.publish_diagnostics(p, "SANY", items)
            published[file] = set(found)
        items = found.get(file, [])
        return {"file": file, "ok": not any(x["severity"] == "error" for v in found.values() for x in v),
                "items": items, "others": {p: v for p, v in found.items() if p != file}}

    def saved(files: list[str]):
        if not cfg.get("check_on_save", True):
            return None
        tla = [f for f in files if f.lower().endswith(".tla")]
        if not tla or not find_jar(cfg) or not find_java(cfg):
            return None

        async def go():
            for f in tla:
                try:
                    await check(f)
                except Exception as e:  # noqa: BLE001
                    ctx.log.info("SANY %s: %s", f, e)
        return go()

    if code is not None:
        code.on_changed.append(saved)
        ctx.on_unload(lambda: saved in code.on_changed and code.on_changed.remove(saved))

    def model(file: str, cfg_file: str | None) -> tuple[str, str]:
        file = os.path.abspath(file)
        if file.lower().endswith(".cfg"):
            cfg_file, file = file, file[:-4] + ".tla"
        cfg_file = cfg_file or file[:-4] + ".cfg"
        if not os.path.isfile(file):
            raise ValueError(f"no spec {file}")
        if not os.path.isfile(cfg_file):
            raise ValueError(f"no {os.path.basename(cfg_file)} next to the spec: TLC needs its model "
                             "(SPECIFICATION Spec, or INIT Init and NEXT Next; INVARIANT TypeOK; CONSTANT N = 3)")
        return file, cfg_file

    def tlc_cmd(file: str, cfg_file: str) -> list[str]:
        java, jar = tools()
        meta = paths.cache_dir() / "tlc" / hashlib.sha1(file.encode()).hexdigest()[:12]
        return [java, "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC", "-noGenerateSpecTE", "-workers", str(cfg.get("workers") or "auto"),
                "-metadir", str(meta), "-config", cfg_file, *[str(a) for a in cfg.get("tlc_args") or []], os.path.basename(file)]

    @ctx.rpc("status")
    async def status(args, call):
        return {"jar": find_jar(cfg), "java": find_java(cfg), "setup": SETUP}

    @ctx.rpc("check")
    async def check_rpc(args, call):
        return await check(args["file"])

    @ctx.rpc("tlc")
    async def tlc(args, call):
        file, cfg_file = model(args["file"], args.get("cfg"))
        cmd = tlc_cmd(file, cfg_file)
        pid = uuid.uuid4().hex[:10]
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        p = await asyncio.create_subprocess_exec(*cmd, cwd=os.path.dirname(file), stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT, **kw)
        procs[pid] = p
        frontend = call.frontend_id

        async def pump():
            text = []
            try:
                while True:
                    chunk = await p.stdout.read(65536)
                    if not chunk:
                        break
                    t = chunk.decode("utf-8", "replace").replace("\r\n", "\n")
                    text.append(t)
                    await ctx.ui.emit("tlc.out", {"id": pid, "text": t}, frontend=frontend)
                rc = await p.wait()
            finally:
                procs.pop(pid, None)
            await ctx.ui.emit("tlc.exit", {"id": pid, "code": rc, "summary": summary("".join(text))}, frontend=frontend)
        asyncio.get_running_loop().create_task(pump())
        return {"id": pid, "dir": os.path.dirname(file), "spec": file, "cfg": cfg_file,
                "cmd": " ".join(["tlc2.TLC", *cmd[cmd.index("tlc2.TLC") + 1:]])}

    @ctx.rpc("stop")
    async def stop(args, call):
        p = procs.get(args.get("id") or "")
        if not p:
            return {"stopped": False}
        try:
            p.kill()
        except ProcessLookupError:
            pass
        return {"stopped": True}

    @ctx.tool("tla_check", "Check a TLA+ spec with SANY (parse and semantic errors); its problems also go to the editor",
              {"file": {"type": "string", "description": "the .tla file"}}, ["file"])
    async def tla_check(args, call):
        return await check(args["file"])

    @ctx.tool("tla_tlc", "Model-check a TLA+ spec with TLC (its <Spec>.cfg next to it, or cfg); waits up to timeout "
              "seconds: the verdict, the state counts and the end of the output (an error trace)",
              {"file": {"type": "string"}, "cfg": {"type": "string"}, "timeout": {"type": "number"}}, ["file"])
    async def tla_tlc(args, call):
        file, cfg_file = model(args["file"], args.get("cfg"))
        try:
            rc, out, err = await ctx.run(tlc_cmd(file, cfg_file), timeout=float(args.get("timeout") or 300), cwd=os.path.dirname(file))
        except TimeoutError as e:
            return {"result": "timeout", "message": str(e)}
        text = out + err
        return {"exit": rc, **summary(text), "output_tail": text[-6000:]}

    def unload():
        for p in list(procs.values()):
            try:
                p.kill()
            except ProcessLookupError:
                pass
    ctx.on_unload(unload)

