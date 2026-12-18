import atexit
import shutil
import tempfile
from pathlib import Path

from nspace.config import Config
from nspace.service import Service


def make_service(extra: dict | None = None) -> tuple[Service, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="nspace-test-"))
    atexit.register(shutil.rmtree, tmp, True)          # tests leave nothing in the temp folder
    data = {"service": {"data_dir": str(tmp / "data"), "port": 0},
            "plugins": {"dirs": [str(tmp / "plugins")], "visualizer": {"viewer": str(tmp / "no-viewer")},
                        "claude": {"scan": "every 1d"},
                        "lang_java": {"server": False}, "lang_kotlin": {"server": False},   # never the real servers
                        "lang_python": {"server": False}},
            "speech": {"enabled": False},           # on by itself where its packages are: never a test's models
            "agent": {"projects_dir": str(tmp / "claude-projects")},
            "code": {"index_dir": str(tmp / "cache" / "code")}}
    if extra:
        from nspace.config import deep_merge
        data = deep_merge(data, extra)
    return Service(Config(data)), tmp
