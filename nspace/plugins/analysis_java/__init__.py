"""Java for execution graphs: facts from the compiled classes of a project with IBM WALA (Extract.java), and the
semantics of java.util.concurrent (pack "java.concurrent": CompletableFuture stages, executors, threads).

Inputs: the project's compiled main classes (Gradle build/classes/java/main, Maven target/classes, IDEA
out/production), found under the project root; [plugins.analysis_java] classes = [...] overrides the search,
libs = [...] adds library jars (more precise: methods of classes extending library classes are read too).
Tests are left out unless include_tests = true.

WALA (Maven Central) and the compiled extractor are kept in <nspace data>/analysis; the first build downloads and
compiles them (a JDK 17+: the one of the Java language server, [plugins.analysis_java] java_home, or JAVA_HOME).
"""
from __future__ import annotations

import asyncio
import glob
import hashlib
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

from nspace.analysis.service import Analyzer, get as analysis

NAME = "analysis_java"
DESCRIPTION = "Java execution graphs: WALA facts from compiled classes, java.util.concurrent semantics"
MODES = ("full", "collector")
DEFAULTS = {"where": "any", "classes": [], "libs": [], "include_tests": False, "java_home": "", "xmx": "4g",
            "timeout": 1800}

MAVEN = "https://repo1.maven.org/maven2"
JARS = [   # (group path, artifact, version): WALA and what it needs at run time
    ("com/ibm/wala", "com.ibm.wala.core", "1.9.0"),
    ("com/ibm/wala", "com.ibm.wala.shrike", "1.9.0"),
    ("com/ibm/wala", "com.ibm.wala.util", "1.9.0"),
    ("com/google/code/gson", "gson", "2.14.0"),
    ("com/google/guava", "guava", "33.7.2-jre"),
    ("com/google/guava", "failureaccess", "1.0.3"),
    ("org/jctools", "jctools-core", "4.0.7"),
    ("org/jspecify", "jspecify", "1.0.1"),
]
SKIP_CALLS = ["java/lang/String", "java/lang/StringBuilder", "java/lang/Integer.valueOf", "java/lang/Long.valueOf",
              "java/lang/Boolean.valueOf", "java/util/Objects", "java/lang/Math", "org/slf4j/"]

CF = r"java/util/concurrent/(CompletableFuture|CompletionStage)"
PACK = [
    {"id": "jdk.cf.then", "kind": "continuation", "call": CF + r"\.(thenApply|thenAccept|thenRun|thenCompose|handle|whenComplete|exceptionally|exceptionallyCompose)(Async)?",
     "callback": 0, "note": "the callback runs when the receiver completes; the result is a new stage"},
    {"id": "jdk.cf.both", "kind": "continuation", "call": CF + r"\.(thenCombine|thenAcceptBoth|runAfterBoth|applyToEither|acceptEither|runAfterEither)(Async)?",
     "callback": 1, "note": "runs when both (either) stages complete"},
    {"id": "jdk.cf.async", "kind": "async", "call": r"java/util/concurrent/CompletableFuture\.(supplyAsync|runAsync)",
     "callback": 0, "note": "the supplier runs on an executor; the future completes with its result"},
    {"id": "jdk.cf.complete", "kind": "complete", "call": r"java/util/concurrent/CompletableFuture\.(complete|completeExceptionally|obtrudeValue|obtrudeException|completeAsync)",
     "note": "completes the receiver: its continuations run"},
    {"id": "jdk.executor", "kind": "async",
     "call": r"java/util/concurrent/(Executor|ExecutorService|ScheduledExecutorService|ThreadPoolExecutor|ScheduledThreadPoolExecutor|ForkJoinPool|AbstractExecutorService)\.(execute|submit|schedule|scheduleAtFixedRate|scheduleWithFixedDelay|invokeAll|invokeAny)",
     "callback": 0, "note": "the task runs later on a pool thread"},
    {"id": "jdk.thread", "kind": "async", "call": r"java/lang/Thread\.(<init>|ofVirtual|startVirtualThread)", "callback": "any",
     "note": "the runnable runs on a new thread"},
    {"id": "jdk.timer", "kind": "async", "call": r"java/util/Timer\.(schedule|scheduleAtFixedRate)", "callback": 0},
]


def data_dir() -> Path:
    from nspace import paths
    return paths.data_dir() / "analysis"


def find_java(cfg: dict) -> str:
    homes = [cfg.get("java_home")]
    try:
        from nspace.plugins.lang_java import find_jdk
        homes.append(find_jdk({}))
    except Exception:  # noqa: BLE001
        pass
    homes.append(os.environ.get("JAVA_HOME"))
    exe = "java.exe" if os.name == "nt" else "java"
    for h in homes:
        if h and (Path(h) / "bin" / exe).exists():
            return str(Path(h) / "bin" / exe)
    j = shutil.which("java")
    if j:
        return j
    raise RuntimeError("no Java found: set [plugins.analysis_java] java_home (JDK 17+) or run scripts/setup_lsp.py")


def ensure_extractor(java: str, log=print) -> tuple[str, str]:
    """(classpath, main class dir): WALA jars downloaded once, Extract.java compiled when it changed."""
    d = data_dir()
    jars = d / "wala"
    jars.mkdir(parents=True, exist_ok=True)
    for group, art, ver in JARS:
        f = jars / f"{art}-{ver}.jar"
        if f.exists() and f.stat().st_size > 0:
            continue
        url = f"{MAVEN}/{group}/{art}/{ver}/{art}-{ver}.jar"
        log(f"downloading {url}")
        with urllib.request.urlopen(url, timeout=120) as r:
            data = r.read()
        try:
            with urllib.request.urlopen(url + ".sha1", timeout=30) as r:
                want = r.read().decode().split()[0].strip()
            if hashlib.sha1(data).hexdigest() != want:
                raise RuntimeError(f"checksum mismatch for {url}")
        except OSError:
            pass
        tmp = f.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(f)
    src = Path(__file__).with_name("Extract.java")
    out = d / "extractor"
    stamp = out / ".source-sha1"
    sha = hashlib.sha1(src.read_bytes()).hexdigest()
    cp = os.pathsep.join(str(p) for p in sorted(jars.glob("*.jar")))
    if not (out / "Extract.class").exists() or not stamp.exists() or stamp.read_text().strip() != sha:
        javac = str(Path(java).with_name("javac.exe" if os.name == "nt" else "javac"))
        if not Path(javac).exists():
            raise RuntimeError(f"no javac next to {java}: a JDK is needed, not a JRE")
        out.mkdir(parents=True, exist_ok=True)
        log("compiling the extractor")
        r = subprocess.run([javac, "--release", "17", "-nowarn", "-encoding", "UTF-8", "-cp", cp, "-d", str(out), str(src)],
                           capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise RuntimeError(f"javac failed: {r.stderr[-3000:]}")
        stamp.write_text(sha)
    return cp, str(out)


def discover(root: str, cfg: dict) -> dict | None:
    """The project's compiled classes (and library jars from the config)."""
    rootp = Path(root)
    if cfg.get("classes"):
        dirs = [str(rootp / c) if not os.path.isabs(c) else c for pat in cfg["classes"] for c in glob.glob(str(rootp / pat), recursive=True)]
    else:
        pats = ["build/classes/java/main", "build/classes/kotlin/main", "target/classes", "out/production/*"]
        if cfg.get("include_tests"):
            pats += ["build/classes/java/test", "target/test-classes"]
        dirs = []
        for pat in pats:
            dirs += glob.glob(str(rootp / pat))
            dirs += glob.glob(str(rootp / "*" / pat))
            dirs += glob.glob(str(rootp / "*" / "*" / pat))
            dirs += glob.glob(str(rootp / "*" / "*" / "*" / pat))
    dirs = sorted({os.path.normpath(d) for d in dirs if os.path.isdir(d)})
    if not dirs:
        return None
    libs = [l for pat in cfg.get("libs") or [] for l in glob.glob(os.path.expanduser(pat), recursive=True)]
    return {"app": dirs, "lib": libs}


def setup(ctx):
    an = analysis(ctx.service)
    an.rules.add_pack("java.concurrent", PACK, "java.util.concurrent: CompletableFuture stages, executors, threads, timers")
    cfg = ctx.config

    async def extract(root: str, inputs: dict, out: Path, progress) -> str:
        java = find_java(cfg)
        cp, main = await asyncio.to_thread(ensure_extractor, java, lambda m: (ctx.log.info(m), progress(m)))
        req = out.with_suffix(".request.json")
        tmp = out.with_suffix(".part")
        req.write_text(json.dumps({**inputs, "out": str(tmp), "skip_calls": SKIP_CALLS}), encoding="utf-8")
        progress(f"reading {len(inputs['app'])} class folders with WALA")

        def run():
            return subprocess.run([java, f"-Xmx{cfg.get('xmx', '4g')}", "-XX:+UseParallelGC",
                                   "-cp", cp + os.pathsep + main, "Extract", str(req)],
                                  capture_output=True, text=True, timeout=float(cfg.get("timeout", 1800)))
        r = await asyncio.to_thread(run)
        err = "\n".join(l for l in r.stderr.splitlines() if not l.startswith("WARNING"))
        if r.returncode or not tmp.exists():
            raise RuntimeError(f"the extractor failed ({r.returncode}): {err[-3000:]}")
        tmp.replace(out)
        ctx.log.info("java facts for %s: %s", root, err.strip().splitlines()[-1] if err.strip() else "")
        return str(out)

    an.register(Analyzer("java", lambda root: discover(root, cfg), extract, ctx.name,
                         "compiled classes read with WALA"))

    def unload():
        an.unregister_owner(ctx.name)
        an.rules.remove_pack("java.concurrent")
    ctx.on_unload(unload)
