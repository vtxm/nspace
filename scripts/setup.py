"""Install what nspace needs on this machine - only what is missing; what is there is left as is, and with everything in
place it neither downloads nor asks anything (the launchers nspace-ide.cmd / nspace-tui.cmd run it before they start).

    python scripts/setup.py            # the Python packages (nspace's own, [code], [ide]), ripgrep, a JDK, the language
                                       # servers (Java, Kotlin), TLA+ (its grammar, tla2tools.jar)
    python scripts/setup.py --check    # only say what is there and what is missing
    python scripts/setup.py --quiet    # print only what it installs (the launchers)

Speech is apart (big models): scripts/setup_speech.py.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import re
import shutil
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
EXTRAS = ("code", "ide")


def requirements() -> list[str]:
    """nspace's own dependencies and those of its [code] and [ide] extras, for this platform."""
    p = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    reqs = list(p.get("dependencies") or [])
    for e in EXTRAS:
        reqs += p.get("optional-dependencies", {}).get(e) or []
    out = []
    for r in reqs:
        spec, _, marker = r.partition(";")
        if marker.strip() and not _marker_ok(marker.strip()):
            continue
        out.append(spec.strip())
    return out


def _marker_ok(marker: str) -> bool:
    m = re.fullmatch(r"sys_platform\s*(==|!=)\s*['\"]([^'\"]+)['\"]", marker)
    if not m:
        return True
    return (sys.platform == m.group(2)) == (m.group(1) == "==")


def missing_packages() -> list[str]:
    """The requirements with no installed distribution (an installed one of another version is left alone)."""
    out = []
    for r in requirements():
        name = re.split(r"[<>=!~\[ ]", r, maxsplit=1)[0]
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            out.append(r)
    return out


def setup_ripgrep(check: bool, say) -> None:
    from nspace import paths
    if paths.tool("rg"):          # also when installed but not on this process's PATH yet (winget, before a login)
        return
    if check:
        return say("missing: ripgrep (Find in Files falls back to git grep)")
    if sys.platform == "win32" and shutil.which("winget"):
        say("installing ripgrep (winget)")
        subprocess.run(["winget", "install", "-e", "--id", "BurntSushi.ripgrep.MSVC", "--silent",
                        "--accept-package-agreements", "--accept-source-agreements"], check=False)
    elif sys.platform == "darwin" and shutil.which("brew"):
        say("installing ripgrep (brew)")
        subprocess.run(["brew", "install", "ripgrep"], check=False)
    else:
        say("ripgrep is missing: install it with your package manager (apt install ripgrep); git grep works meanwhile")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    say = print

    miss = missing_packages()
    if miss:
        if a.check:
            say("missing Python packages: " + ", ".join(miss))
        else:
            say("installing: " + ", ".join(miss))
            subprocess.run([sys.executable, "-m", "pip", "install", *miss], check=True)
    elif not a.quiet:
        say("Python packages: all there")
    setup_ripgrep(a.check, say)

    import setup_lsp
    if a.quiet:                      # its report only when it does something: it prints "downloading" when it does
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            setup_lsp.main(["--check"] if a.check else [])
        done = [ln for ln in buf.getvalue().splitlines() if ln.strip().startswith(("downloading", "->"))]
        for ln in done:
            say(ln.strip())
    else:
        setup_lsp.main(["--check"] if a.check else [])
    if not a.check:                  # done for this code: the IDE's starts do not run it again until an update
        from nspace.ide.launch import mark_setup_done
        mark_setup_done()
    return 0


if __name__ == "__main__":
    sys.exit(main())
