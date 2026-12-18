"""Secrets of plugins (API tokens and the like): encrypted files in the user's data folder, the key held by the OS.

Nothing is kept in the clear on disk. A secret is one file `<data>/secrets/<name>.secret`; what it holds is encrypted
with a key the operating system keeps for the user:
- Windows: DPAPI (CryptProtectData). The key comes from the user's Windows login: no password to type, and the file
  is useless for another user or on another machine (copied, committed, synced).
- macOS: a random master key in the login Keychain (`security`), the files AES-GCM encrypted with it.
- Linux desktop: the same with the Secret Service (GNOME Keyring, KWallet) through `secret-tool` (libsecret-tools) or
  the `keyring` package.
- Linux server (a VPS: no desktop session, no Secret Service): systemd credentials - the master key encrypted by the
  host's systemd key (or the TPM) in /etc/credstore.encrypted/, readable by root only; systemd decrypts it into RAM
  ($CREDENTIALS_DIRECTORY, tmpfs) for the nspace service unit (`nspace secret systemd` sets it up). Without that: a key
  file ~/.config/nspace/secrets.key (mode 600, outside the data and every project) - protected by file permissions,
  as an ssh key is.
The secret's name is bound to its file (DPAPI entropy / AES-GCM associated data): a file renamed to another name does
not decrypt.

Who reads a secret: the service, for a plugin that declared it (SECRETS in the module or [secrets] in plugin.toml),
only when the plugin asks (ctx.secrets.get / ctx.secrets.env), nothing cached; every read is written to the access log
(names only). The value is never returned over HTTP or MCP: the user types it in the IDE (a dialog the plugin's first
start brings up) or `nspace secret set NAME`, and the agent sees names only.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("nspace.secrets")

NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,99}$")
MAGIC = b"NSPACE-SECRET-1\n"
KEY_SERVICE, KEY_ACCOUNT = "nspace", "secrets-master-key"


class SecretError(Exception):
    pass


class SecretMissing(SecretError, KeyError):
    """The secret is not set (yet): the user is asked for it."""


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME.match(name):
        raise SecretError(f"bad secret name {name!r}: lowercase letters, digits, . _ - (e.g. teamcity.token)")
    return name


# ---------------------------------------------------------------------------------------------- backends
class Dpapi:
    """Windows: CryptProtectData under the current user."""
    id = "dpapi"

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
        self.ct, self.Blob = ctypes, Blob
        self.crypt = ctypes.windll.crypt32
        self.kernel = ctypes.windll.kernel32

    def _blob(self, data: bytes):
        buf = self.ct.create_string_buffer(data, len(data))
        return self.Blob(len(data), self.ct.cast(buf, self.ct.POINTER(self.ct.c_char))), buf

    def _take(self, blob) -> bytes:
        try:
            return self.ct.string_at(blob.pbData, blob.cbData)
        finally:
            self.kernel.LocalFree(blob.pbData)

    def seal(self, name: str, data: bytes) -> bytes:
        src, _b1 = self._blob(data)
        ent, _b2 = self._blob(f"nspace:{name}".encode())
        out = self.Blob()
        if not self.crypt.CryptProtectData(self.ct.byref(src), "nspace secret", self.ct.byref(ent), None, None, 0x1,
                                           self.ct.byref(out)):          # 0x1: CRYPTPROTECT_UI_FORBIDDEN
            raise SecretError(f"DPAPI could not encrypt (error {self.ct.GetLastError()})")
        return self._take(out)

    def open(self, name: str, data: bytes) -> bytes:
        src, _b1 = self._blob(data)
        ent, _b2 = self._blob(f"nspace:{name}".encode())
        out = self.Blob()
        if not self.crypt.CryptUnprotectData(self.ct.byref(src), None, self.ct.byref(ent), None, None, 0x1,
                                             self.ct.byref(out)):
            raise SecretError("DPAPI could not decrypt: the file belongs to another user or machine, or was changed")
        return self._take(out)


class MasterKey:
    """macOS / Linux: a random 256-bit key in the OS keyring, files sealed with AES-GCM (the `cryptography` package).
    The key is read from the keyring on each use and not kept."""
    id = "aesgcm"

    def __init__(self, keyring=None):
        self.kr = keyring or os_keyring()

    def _key(self, create: bool) -> bytes:
        k = self.kr.get()
        if k:
            return base64.b64decode(k)
        if not create:
            raise SecretError(f"the master key is not in {self.kr.label}: secrets set elsewhere cannot be read here")
        k = os.urandom(32)
        self.kr.set(base64.b64encode(k).decode())
        return k

    @staticmethod
    def _aes(key: bytes):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError as e:
            raise SecretError("secrets on this system need the `cryptography` package: pip install cryptography") from e
        return AESGCM(key)

    def seal(self, name: str, data: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aes(self._key(True)).encrypt(nonce, data, f"nspace:{name}".encode())

    def open(self, name: str, data: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        try:
            return self._aes(self._key(False)).decrypt(data[:12], data[12:], f"nspace:{name}".encode())
        except InvalidTag as e:
            raise SecretError("could not decrypt: another master key, or the file was changed") from e


class SecretTool:
    """Linux Secret Service through `secret-tool` (libsecret): the value goes over stdin / stdout, never argv."""
    label = "the Secret Service (secret-tool)"

    def get(self) -> str | None:
        r = subprocess.run(["secret-tool", "lookup", "service", KEY_SERVICE, "account", KEY_ACCOUNT],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() or None if r.returncode == 0 else None

    def set(self, value: str) -> None:
        r = subprocess.run(["secret-tool", "store", "--label=nspace secrets master key", "service", KEY_SERVICE,
                            "account", KEY_ACCOUNT], input=value, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise SecretError(f"secret-tool store failed: {r.stderr.strip() or r.returncode} (is a keyring running "
                              "and unlocked?)")


class MacKeychain:
    """macOS login Keychain through `security`."""
    label = "the login Keychain"

    def get(self) -> str | None:
        r = subprocess.run(["security", "find-generic-password", "-s", KEY_SERVICE, "-a", KEY_ACCOUNT, "-w"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() or None if r.returncode == 0 else None

    def set(self, value: str) -> None:
        # `security` takes the password as an argument (-w): only this once, when the master key is created
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEY_SERVICE, "-a", KEY_ACCOUNT,
                            "-l", "nspace secrets master key", "-w", value], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise SecretError(f"security add-generic-password failed: {r.stderr.strip()}")


class PyKeyring:
    """The `keyring` package (any OS keyring it supports)."""

    def __init__(self):
        import keyring
        self.k = keyring
        self.label = f"the keyring ({type(keyring.get_keyring()).__name__})"

    def get(self) -> str | None:
        return self.k.get_password(KEY_SERVICE, KEY_ACCOUNT)

    def set(self, value: str) -> None:
        self.k.set_password(KEY_SERVICE, KEY_ACCOUNT, value)


class SystemdCredential:
    """A Linux server: the master key given by systemd to the service unit (LoadCredentialEncrypted=), decrypted in
    RAM under $CREDENTIALS_DIRECTORY. Read-only here: `nspace secret systemd` creates it (root)."""
    label = "systemd credentials"
    NAME = "nspace-master-key"

    def __init__(self, directory: str):
        self.file = Path(directory) / self.NAME

    def get(self) -> str | None:
        try:
            return self.file.read_text().strip() or None
        except OSError:
            return None

    def set(self, value: str) -> None:
        raise SecretError("the systemd credential is read-only for the service: `nspace secret systemd` makes it")


class KeyFile:
    """The fallback where the OS keeps no keys for the user (a server without systemd credentials): the master key in
    ~/.config/nspace/secrets.key, mode 600 - outside the data folder and every project."""

    def __init__(self, path: Path | None = None):
        self.path = path or key_file_path()
        self.label = f"the key file {self.path}"

    def get(self) -> str | None:
        try:
            return self.path.read_text().strip() or None
        except OSError:
            return None

    def set(self, value: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value + "\n")
        log.warning("secrets: no OS keyring here, the master key is in %s (mode 600); on a server, "
                    "`nspace secret systemd` moves it into systemd credentials", self.path)


def key_file_path() -> Path:
    from nspace import paths
    return paths.config_dir() / "secrets.key"


def _session_bus() -> bool:
    return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or Path(f"/run/user/{os.getuid()}/bus").exists()


def os_keyring():
    """Where the master key lives, best first: macOS Keychain; systemd credentials (a server unit); the Secret Service
    (a Linux desktop); the key file (anything else)."""
    if sys.platform == "darwin" and shutil.which("security"):
        return MacKeychain()
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds and (Path(creds) / SystemdCredential.NAME).is_file():
        return SystemdCredential(creds)
    if _session_bus():
        try:
            import keyring  # noqa: F401
            k = PyKeyring()
            if "fail" not in k.label.lower() and "null" not in k.label.lower():
                return k
        except Exception:  # noqa: BLE001
            pass
        if shutil.which("secret-tool"):
            return SecretTool()
    return KeyFile()


def default_backend():
    return Dpapi() if os.name == "nt" else MasterKey()


# ---------------------------------------------------------------------------------------------- the store
class SecretStore:
    def __init__(self, directory: str | os.PathLike, backend=None, access_log: str | os.PathLike | None = None):
        self.dir = Path(directory)
        self._backend = backend
        self.access_log = Path(access_log) if access_log else None

    @property
    def backend(self):
        if self._backend is None:
            self._backend = default_backend()
        return self._backend

    def _file(self, name: str) -> Path:
        return self.dir / f"{check_name(name)}.secret"

    def has(self, name: str) -> bool:
        return self._file(name).is_file()

    def names(self) -> list[dict]:
        if not self.dir.is_dir():
            return []
        out = []
        for f in sorted(self.dir.glob("*.secret")):
            out.append({"name": f.stem, "updated": int(f.stat().st_mtime)})
        return out

    def set(self, name: str, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise SecretError("an empty secret")
        b = self.backend
        sealed = b.seal(name, value.encode("utf-8"))
        self.dir.mkdir(parents=True, exist_ok=True)
        _private_dir(self.dir)
        head = json.dumps({"backend": b.id, "name": name, "set": int(time.time())}).encode() + b"\n"
        tmp = self._file(name).with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(MAGIC + head + base64.b64encode(sealed) + b"\n")
        os.replace(tmp, self._file(name))

    def get(self, name: str, who: str = "") -> str:
        f = self._file(name)
        try:
            raw = f.read_bytes()
        except FileNotFoundError:
            raise SecretMissing(name) from None
        if not raw.startswith(MAGIC):
            raise SecretError(f"{f}: not an nspace secret")
        head, _, body = raw[len(MAGIC):].partition(b"\n")
        meta = json.loads(head)
        if meta.get("name") != name:
            raise SecretError(f"{f}: holds {meta.get('name')!r}, not {name!r}")
        if meta.get("backend") != self.backend.id:
            raise SecretError(f"{name}: sealed with {meta.get('backend')}, this system has {self.backend.id}: set it again")
        value = self.backend.open(name, base64.b64decode(body.strip())).decode("utf-8")
        self._audit("read", name, who)
        return value

    def delete(self, name: str, who: str = "") -> bool:
        f = self._file(name)
        if not f.exists():
            return False
        f.unlink()
        self._audit("delete", name, who)
        return True

    def _audit(self, what: str, name: str, who: str) -> None:
        if not self.access_log:
            return
        try:
            self.access_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.access_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "what": what, "name": name,
                                     "who": who or "?"}) + "\n")
        except OSError:
            pass

    def accesses(self, limit: int = 200) -> list[dict]:
        try:
            lines = self.access_log.read_text(encoding="utf-8").splitlines()[-limit:] if self.access_log else []
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]


def _private_dir(d: Path) -> None:
    """The folder readable by its owner only (POSIX); on Windows the user's AppData already is."""
    if os.name != "nt":
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass


def declared_secrets(module, manifest: dict) -> dict[str, dict]:
    """What a plugin says it needs: SECRETS = {"name": {"title", "help", "url"}} in the module, or [secrets."name"]
    in plugin.toml (a plain string is the title)."""
    out: dict[str, dict] = {}
    for src in (getattr(module, "SECRETS", None) or {}, manifest.get("secrets") or {}):
        items = src.items() if isinstance(src, dict) else ((n, {}) for n in src)
        for name, spec in items:
            spec = {"title": spec} if isinstance(spec, str) else dict(spec or {})
            out[check_name(name)] = {"title": spec.get("title") or name, "help": spec.get("help", ""),
                                     "url": spec.get("url", ""), "optional": bool(spec.get("optional"))}
    return out
