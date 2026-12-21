"""Install the language tools nspace uses into <nspace data>/lsp (Windows: %LOCALAPPDATA%\\nspace\\lsp; Linux:
~/.local/share/nspace/lsp; see nspace/paths.py): for Java and Kotlin their language servers (and a JDK for them), for
TLA+ its tree-sitter grammar (pip) and tla2tools.jar (SANY, TLC; the latest release of tlaplus/tlaplus).

    python scripts/setup_lsp.py              # all: JDK 25 if the system Java is older, JDT LS, Kotlin LSP, TLA+
    python scripts/setup_lsp.py --check      # report what is found
    python scripts/setup_lsp.py --only java  # or kotlin, tla
    python scripts/setup_lsp.py --update     # also move Kotlin LSP to its current release (it expires)

Only what is missing is installed: what is there is left as is, and nothing is downloaded when all is there.

An existing vimconf installation (${XDG_DATA_HOME:-~/.local/share}/vimconf) is found by the language plugins as
well, so nothing has to be downloaded twice. Kotlin LSP releases expire: run this again to move to the current one.
The code index and ripgrep work without any of this.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nspace import paths  # noqa: E402

DEST = paths.data_dir() / "lsp"
JDTLS_URL = "https://download.eclipse.org/jdtls/milestones/1.63.0/jdt-language-server-1.63.0-202610191322.tar.gz"
ADOPTIUM = "https://api.adoptium.net/v3/binary/latest/25/ga/{os}/{arch}/jdk/hotspot/normal/eclipse"
KOTLIN_RELEASES = "https://api.github.com/repos/Kotlin/kotlin-lsp/releases/latest"
TLA_JAR_URL = "https://github.com/tlaplus/tlaplus/releases/latest/download/tla2tools.jar"
KOTLIN_URL = "https://download.jetbrains.com/language-server/kotlin-server/{v}/kotlin-server-{v}{suffix}.{ext}"


def get(url: str) -> bytes:
    print("  downloading", url, flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "nspace-setup"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return r.read()


def unpack(data: bytes, dest: Path, strip: bool = False) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="nspace-lsp-"))
    if data[:2] == b"PK":
        zipfile.ZipFile(io.BytesIO(data)).extractall(tmp)
    else:
        tarfile.open(fileobj=io.BytesIO(data)).extractall(tmp)
    src = tmp
    if strip:
        kids = [p for p in tmp.iterdir()]
        if len(kids) == 1 and kids[0].is_dir():
            src = kids[0]
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    for p in dest.rglob("bin/*"):
        try:
            p.chmod(p.stat().st_mode | 0o111)
        except OSError:
            pass


def java_version(java: str) -> int:
    try:
        out = subprocess.run([java, "-version"], capture_output=True, text=True).stderr
        m = re.search(r'version "(\d+)', out)
        return int(m.group(1)) if m else 0
    except OSError:
        return 0


def osarch() -> tuple[str, str]:
    sysname = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}[platform.system()]
    m = platform.machine().lower()
    arch = "aarch64" if m in ("arm64", "aarch64") else "x64"
    return sysname, arch


def setup_jdk(check: bool, need: int = 21) -> None:
    """A JDK into <data>/lsp/jdk when there is no Java `need`+ (JDT LS and Kotlin LSP: 21; TLA+ tools: 11)."""
    system_java = shutil.which("java")
    v = java_version(system_java) if system_java else 0
    jdk = DEST / "jdk"
    have = (jdk / "bin" / ("java.exe" if os.name == "nt" else "java")).exists()
    print(f"java: system {v or 'none'}, bundled {'yes' if have else 'no'}")
    if check or v >= need or have:
        return
    o, a = osarch()
    unpack(get(ADOPTIUM.format(os=o, arch=a)), jdk, strip=True)
    if o == "mac" and (jdk / "Contents" / "Home").exists():
        home = jdk / "Contents" / "Home"
        tmp = jdk.with_name("jdk-home")
        shutil.move(str(home), str(tmp))
        shutil.rmtree(jdk)
        tmp.rename(jdk)


def setup_java(check: bool) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from nspace.plugins.lang_java import find_jdtls
    cmd = find_jdtls({})
    print("jdtls:", " ".join(cmd) if cmd else "not found")
    if check or cmd:
        return
    unpack(get(JDTLS_URL), DEST / "jdtls")


def setup_kotlin(check: bool, update: bool = False) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from nspace.plugins.lang_kotlin import find_server
    cmd = find_server({})
    print("kotlin lsp:", " ".join(cmd) if cmd else "not found")
    if check or (cmd and not update):           # there: kept (--update moves it to the current release)
        return
    rel = json.loads(get(KOTLIN_RELEASES))
    version = rel["tag_name"].rsplit("/v", 1)[-1].lstrip("v")
    stamp = DEST / "kotlin" / ".version"
    if stamp.exists() and stamp.read_text().strip() == version and cmd:
        print("  current:", version)
        return
    o, a = osarch()
    # releases since 2026 ship a VS Code extension per platform (kotlin-server-<x>-win-amd64.vsix, a zip) with the
    # server (and its own JBR) in extension/server; the links are in the release notes
    plat = {"windows": "win", "mac": "mac", "linux": "linux"}[o] + "-" + ("aarch64" if a == "aarch64" else "amd64")
    links = re.findall(r"https://download\.jetbrains\.com/\S+?\.(?:vsix|zip|tar\.gz)(?=[\s)\]\"'>]|$)", rel.get("body") or "")
    links += [x["browser_download_url"] for x in rel.get("assets", [])]
    url = next((u for u in links if f"-{plat}.vsix" in u), None)
    if url is None:                         # the older layout: one archive per platform family
        suffix = "-aarch64" if a == "aarch64" else ""
        url = KOTLIN_URL.format(v=version, suffix=suffix, ext="zip" if o == "windows" else "tar.gz")
    data = get(url)
    try:
        want = get(url + ".sha256").split()[0].decode()
        if hashlib.sha256(data).hexdigest() != want:
            raise SystemExit("kotlin lsp: checksum mismatch")
    except OSError:
        print("  (no checksum published)")
    dest = DEST / "kotlin"
    if url.endswith(".vsix"):
        tmp = Path(tempfile.mkdtemp(prefix="nspace-kotlin-"))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for m in z.namelist():
                if m.startswith("extension/server/") and not m.endswith("/"):
                    z.extract(m, tmp)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(tmp / "extension" / "server"), str(dest))
        shutil.rmtree(tmp, ignore_errors=True)
        if o != "windows":
            for f in (dest / "bin").glob("*"):
                f.chmod(0o755)
            for f in (dest / "jbr" / "bin").glob("*"):
                f.chmod(0o755)
    else:
        unpack(data, dest, strip=True)
        if not (dest / "bin").exists():           # the server may sit one level deeper
            found = next((p.parent.parent for p in dest.rglob("bin/intellij-server*")), None)
            if found and found != dest:
                tmp = DEST / "kotlin-tmp"
                shutil.move(str(found), str(tmp))
                shutil.rmtree(dest)
                tmp.rename(dest)
    (DEST / "kotlin" / ".version").write_text(version)


def setup_tla(check: bool) -> None:
    """TLA+: the grammar the terminal IDE highlights with (pip, into the Python nspace runs on), tla2tools.jar (SANY
    checks a spec on save, TLC model-checks it), and Java for it (the JDK above when there is none)."""
    try:
        import tree_sitter_tlaplus  # noqa: F401
        print("tla grammar: installed")
    except ImportError:
        print("tla grammar: not installed")
        if not check:
            subprocess.run([sys.executable, "-m", "pip", "install", "tree-sitter-tlaplus>=1.5,<2"], check=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from nspace.plugins.tla import find_jar
    jar = find_jar({})
    print("tla2tools.jar:", jar or "not found")
    if check or jar:
        return
    data = get(TLA_JAR_URL)
    if data[:2] != b"PK":
        raise SystemExit("tla2tools.jar: the download is not a jar")
    dest = DEST / "tla" / "tla2tools.jar"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    print("  ->", dest)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--only", choices=["java", "kotlin", "tla"])
    ap.add_argument("--update", action="store_true", help="Kotlin LSP: the current release even when one is there")
    a = ap.parse_args(argv)
    print("rg:", shutil.which("rg") or "not found (text search falls back to git grep; install ripgrep)")
    if a.only in (None, "java"):
        setup_jdk(a.check)
        setup_java(a.check)
    if a.only in (None, "kotlin"):
        if a.only == "kotlin":
            setup_jdk(a.check)
        setup_kotlin(a.check, a.update)
    if a.only in (None, "tla"):
        if a.only == "tla":
            setup_jdk(a.check, need=11)     # TLA+ tools run on Java 11+: a JDK only when there is none
        setup_tla(a.check)
    return 0


if __name__ == "__main__":
    sys.exit(main())
