from pathlib import Path
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import unittest
from tempfile import TemporaryDirectory
from PySide6.QtWidgets import QApplication
from ytcomment.qt_gui import DeskWindow
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow
from ytcomment.session import SessionFiles
from ytcomment.models import Job
from unittest.mock import patch


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_demo_cannot_send(self):
        with TemporaryDirectory() as name, patch.object(SessionFiles, "read", lambda self, key, default=None: default):
            files = SessionFiles(name)
            window = DeskWindow(CommentWorkflow(files, State(files)), demo=True)
            window.replace_plan([Job("abcdefghijk", "draft")])
            self.assertFalse(window.send_btn.isEnabled())
            self.assertEqual(len(window.flow.jobs), 1)
            window.close()

    def test_only_preferences_survive(self):
        from PySide6.QtCore import QSettings
        with TemporaryDirectory() as name, patch.object(SessionFiles, "read", lambda self, key, default=None: default):
            prefs = QSettings(str(Path(name) / "prefs.ini"), QSettings.Format.IniFormat)
            files = SessionFiles(name)
            with patch("PySide6.QtCore.QSettings", return_value=prefs):
                first = DeskWindow(CommentWorkflow(files, State(files)))
                first.delay_spin.setValue(12)
                first.blacklist_edit.setText("private text")
                first.close()
                second = DeskWindow(CommentWorkflow(files, State(files)))
                self.assertEqual(second.delay_spin.value(), 12)
                self.assertEqual(second.blacklist_edit.text(), "")
                self.assertEqual(prefs.allKeys(), ["delay"])
                second.close()
