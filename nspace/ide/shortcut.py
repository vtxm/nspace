"""A launcher for the IDE in the system menu, ready to pin to the taskbar / dock.

    nspace ide --install-shortcut [--desktop]     Windows: Start menu (and desktop) "nspace IDE";
                                                  Linux: ~/.local/share/applications/nspace-ide.desktop
    nspace ide --remove-shortcut

Windows: the shortcut runs `pythonw.exe -m nspace.ide` (no console window) with the nspace icon and the
AppUserModelID "nspace.ide". The window sets the same id, so the pinned icon and the running window are one taskbar
button. Windows does not let programs pin themselves: open Start, find "nspace IDE", right click → Pin to taskbar.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from nspace.ide.launch import APP_ID, ICON_ICO, ICON_PNG

NAME = "nspace IDE"

# A shortcut with an AppUserModelID needs IPropertyStore, which WScript.Shell does not offer: a few lines of C#
# compiled by PowerShell on the fly (no extra Python packages). Arguments come in environment variables.
_PS = r'''
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;
namespace NspaceLnk {
  [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int cch, IntPtr pfd, uint flags);
    void GetIDList(out IntPtr ppidl);
    void SetIDList(IntPtr pidl);
    void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetHotkey(out short w);
    void SetHotkey(short w);
    void GetShowCmd(out int i);
    void SetShowCmd(int i);
    void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int cch, out int i);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string s, int i);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string s, uint r);
    void Resolve(IntPtr hwnd, uint flags);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string s);
  }
  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore {
    void GetCount(out uint c);
    void GetAt(uint i, out PropertyKey k);
    void GetValue(ref PropertyKey k, out PropVariant v);
    void SetValue(ref PropertyKey k, ref PropVariant v);
    void Commit();
  }
  [StructLayout(LayoutKind.Sequential, Pack = 4)]
  public struct PropertyKey { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Explicit, Size = 16)]
  public struct PropVariant { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }
  [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class CShellLink {}
  public static class Maker {
    public static void Make(string lnk, string target, string args, string dir, string icon, string desc, string appId) {
      var link = (IShellLinkW)new CShellLink();
      link.SetPath(target); link.SetArguments(args); link.SetWorkingDirectory(dir);
      link.SetIconLocation(icon, 0); link.SetDescription(desc);
      var store = (IPropertyStore)link;
      var key = new PropertyKey { fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 };
      var pv = new PropVariant { vt = 31, p = Marshal.StringToCoTaskMemUni(appId) };   // VT_LPWSTR
      store.SetValue(ref key, ref pv);
      store.Commit();
      Marshal.FreeCoTaskMem(pv.p);
      ((IPersistFile)link).Save(lnk, true);
    }
  }
}
"@
foreach ($lnk in $env:NS_LNK.Split('|')) {
  [NspaceLnk.Maker]::Make($lnk, $env:NS_TARGET, $env:NS_ARGS, $env:NS_DIR, $env:NS_ICON, $env:NS_DESC, $env:NS_APPID)
}
'''

# the plain way, if compiling C# is not allowed: a shortcut without the id (pinning still works, the running window
# may show as a second button next to the pinned one)
_PS_PLAIN = r'''
$ErrorActionPreference = 'Stop'
$sh = New-Object -ComObject WScript.Shell
foreach ($lnk in $env:NS_LNK.Split('|')) {
  $s = $sh.CreateShortcut($lnk)
  $s.TargetPath = $env:NS_TARGET; $s.Arguments = $env:NS_ARGS; $s.WorkingDirectory = $env:NS_DIR
  $s.IconLocation = $env:NS_ICON + ',0'; $s.Description = $env:NS_DESC
  $s.Save()
}
'''


def _python_gui() -> str:
    """pythonw.exe next to the running python (a venv has one too): no console window."""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


def _store_python() -> bool:
    return "WindowsApps" in sys.executable or "PythonSoftwareFoundation" in sys.executable


def _win_places(desktop: bool) -> list[Path]:
    start = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"
    out = [start / f"{NAME}.lnk"]
    if desktop:
        out.append(Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / f"{NAME}.lnk")
    return out


def _marker() -> Path:
    from nspace import paths
    return paths.data_dir() / "ide" / "shortcut.json"


def _powershell(script: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "-"],
                          input=script, text=True, capture_output=True, env={**os.environ, **env},
                          creationflags=0x08000000)       # CREATE_NO_WINDOW


def install(desktop: bool = False) -> list[str]:
    if os.name == "nt":
        places = _win_places(desktop)
        for p in places:
            p.parent.mkdir(parents=True, exist_ok=True)
        env = {"NS_LNK": "|".join(map(str, places)), "NS_TARGET": _python_gui(), "NS_ARGS": "-m nspace.ide",
               "NS_DIR": str(Path.home()), "NS_ICON": str(ICON_ICO), "NS_DESC": "nspace IDE", "NS_APPID": APP_ID}
        r = _powershell(_PS, env)
        with_id = r.returncode == 0 and all(p.exists() for p in places)
        if not with_id:
            print(f"(the shortcut with the taskbar id failed: {(r.stderr or r.stdout).strip()[:600]}; making a plain one)")
            r2 = _powershell(_PS_PLAIN, env)
            if r2.returncode != 0 or not all(p.exists() for p in places):
                raise RuntimeError(f"could not create the shortcut:\n{r.stderr.strip()}\n{r2.stderr.strip()}")
        if _store_python():
            print("note: this is the Microsoft Store Python; it redirects writes under AppData into its own sandbox, so the\n"
                  "Start menu may not see the shortcut. Use --desktop and pin the desktop shortcut, or install Python from\n"
                  "python.org.")
        _marker().parent.mkdir(parents=True, exist_ok=True)
        _marker().write_text(json.dumps({"app_id": with_id, "places": [str(p) for p in places]}), encoding="utf-8")
        return [str(p) for p in places]
    if sys.platform == "darwin":
        raise RuntimeError("macOS: no launcher yet; run `nspace ide` (or make an Automator app that runs it)")
    apps = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    f = apps / "nspace-ide.desktop"
    f.write_text("[Desktop Entry]\nType=Application\nName=nspace IDE\nComment=Code, git and agent sessions\n"
                 f"Exec={sys.executable} -m nspace.ide %F\nIcon={ICON_PNG}\nTerminal=false\n"
                 "Categories=Development;IDE;\nStartupWMClass=nspace\nMimeType=inode/directory;text/plain;\n",
                 encoding="utf-8")
    out = [str(f)]
    if desktop:
        d = Path.home() / "Desktop" / "nspace-ide.desktop"
        if d.parent.exists():
            d.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            d.chmod(0o755)
            out.append(str(d))
    return out


def remove() -> list[str]:
    gone = []
    if os.name == "nt":
        cands = _win_places(True)
    else:
        cands = [Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "applications/nspace-ide.desktop",
                 Path.home() / "Desktop/nspace-ide.desktop"]
    for p in cands:
        if p.exists():
            p.unlink()
            gone.append(str(p))
    try:
        _marker().unlink()
    except OSError:
        pass
    return gone


# ---------------------------------------------------------------------------------------------- file types (Windows)
PROGID = "nspace.ide.file"


def _open_command() -> str:
    return f'"{_python_gui()}" -m nspace.ide "%1"'


def associate(exts: list[str], default: bool = True) -> list[str]:
    """Windows: files with these extensions open in the nspace IDE (a running one gets a tab).

    Written for the current user only (HKCU\\Software\\Classes, no admin rights). For a new extension nspace becomes
    the default program; for one that already has a program chosen by the user (.txt with Notepad, say) Windows keeps
    the user's choice, and nspace appears in "Open with" (and in "Choose another app → Always").
    """
    if os.name != "nt":
        raise RuntimeError("file types: Windows only (Linux: the .desktop file from --install-shortcut lists MimeType)")
    import winreg as R
    root = R.HKEY_CURRENT_USER
    base = r"Software\Classes"
    with R.CreateKey(root, rf"{base}\{PROGID}") as k:
        R.SetValueEx(k, "", 0, R.REG_SZ, "nspace file")
        R.SetValueEx(k, "FriendlyTypeName", 0, R.REG_SZ, "nspace file")
    with R.CreateKey(root, rf"{base}\{PROGID}\DefaultIcon") as k:
        R.SetValueEx(k, "", 0, R.REG_SZ, f"{ICON_ICO},0")
    with R.CreateKey(root, rf"{base}\{PROGID}\shell\open") as k:
        R.SetValueEx(k, "FriendlyAppName", 0, R.REG_SZ, NAME)
    with R.CreateKey(root, rf"{base}\{PROGID}\shell\open\command") as k:
        R.SetValueEx(k, "", 0, R.REG_SZ, _open_command())
    done = []
    for ext in exts:
        ext = "." + ext.lstrip(".*").lower()
        with R.CreateKey(root, rf"{base}\{ext}") as k:
            try:
                cur = R.QueryValueEx(k, "")[0]
            except OSError:
                cur = ""
            if default and (not cur or cur == PROGID):
                R.SetValueEx(k, "", 0, R.REG_SZ, PROGID)
        with R.CreateKey(root, rf"{base}\{ext}\OpenWithProgids") as k:
            R.SetValueEx(k, PROGID, 0, R.REG_NONE, b"")
        done.append(ext)
    _notify()
    return done


def unassociate(exts: list[str]) -> list[str]:
    if os.name != "nt":
        return []
    import winreg as R
    root = R.HKEY_CURRENT_USER
    done = []
    for ext in exts:
        ext = "." + ext.lstrip(".*").lower()
        try:
            with R.OpenKey(root, rf"Software\Classes\{ext}\OpenWithProgids", 0, R.KEY_SET_VALUE) as k:
                R.DeleteValue(k, PROGID)
        except OSError:
            pass
        try:
            with R.OpenKey(root, rf"Software\Classes\{ext}", 0, R.KEY_ALL_ACCESS) as k:
                if R.QueryValueEx(k, "")[0] == PROGID:
                    R.DeleteValue(k, "")
        except OSError:
            pass
        done.append(ext)
    _notify()
    return done


def _notify() -> None:
    """Tell Explorer that file associations changed (icons and "Open with" update without a restart)."""
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except Exception:  # noqa: BLE001
        pass
