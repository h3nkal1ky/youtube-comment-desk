import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from ytcomment.security import SystemVault
from ytcomment.session import SessionFiles
from ytcomment.storage import State
from ytcomment.models import Job


class SessionTests(unittest.TestCase):
    def test_restart(self):
        with TemporaryDirectory() as name:
            files = SessionFiles(name)
            state = State(files)
            state.save()
            files.save_plan([Job("abcdefghijk", "draft")])
            self.assertEqual(len(files.load_plan()), 1)
            self.assertFalse(list(Path(name).iterdir()))
            self.assertEqual(SessionFiles(name).load_plan(), [])

    def test_no_aliasing(self):
        with TemporaryDirectory() as name:
            files = SessionFiles(name)
            files.write("state.dpapi", {"a": []})
            files.read("state.dpapi")["a"].append("changed")
            self.assertEqual(files.read("state.dpapi"), {"a": []})

    def test_portable_vault_contract(self):
        vault = SystemVault.__new__(SystemVault)
        vault.backend = Mock()
        vault.service, vault.key = "test", "example"
        vault.backend.get_password.return_value = json.dumps({"token": "mock"})
        self.assertEqual(vault.load(), {"token": "mock"})
        vault.delete()
        vault.backend.delete_password.assert_called_once_with("test", "example")
