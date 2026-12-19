"""[ide] service = false: the IDE is an editor only (a VPS) - it neither starts nor joins the nspace service."""
import tempfile
import types
import unittest
from pathlib import Path

from nspace.cli import ide_uses_service


class EditorOnlyTest(unittest.TestCase):
    def ask(self, text: str | None, no_service=False) -> bool:
        cfg = None
        if text is not None:
            cfg = Path(tempfile.mkdtemp()) / "config.toml"
            cfg.write_text(text)
        return ide_uses_service(types.SimpleNamespace(no_service=no_service, config=str(cfg) if cfg else None))

    def test_the_config_turns_the_service_off(self):
        self.assertFalse(self.ask("[ide]\nservice = false\n"))
        self.assertTrue(self.ask("[ide]\nservice = true\n"))
        self.assertTrue(self.ask("[service]\nport = 8770\n"))          # not said: as before, with the service
        self.assertFalse(self.ask("[ide]\nservice = true\n", no_service=True))   # --no-service wins


if __name__ == "__main__":
    unittest.main()
