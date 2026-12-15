"""Static checks for Qt/Fluent architecture even without GUI wheels on Linux CI."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class QtBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui_source = __import__('ui_source').sources()
        cls.ui = ast.parse(cls.ui_source)
        cls.work = ast.parse((ROOT/'ytcomment/workflow.py').read_text(encoding='utf-8'))

    def test_is_pyside6_fluent_gui(self):
        self.assertIn('from PySide6.QtCore import', self.ui_source)
        self.assertIn('from qfluentwidgets import', self.ui_source)
        self.assertIn('FluentWindow', self.ui_source)
        self.assertIn('self.addSubInterface', self.ui_source)

    def test_api_work_in_qthreadpool(self):
        self.assertIn('self.pool.start(task)', self.ui_source)
        self.assertIn('task.signals.progress.connect', self.ui_source)
        self.assertIn('task.signals.succeeded.connect', self.ui_source)
        self.assertIn('task.signals.failed.connect', self.ui_source)

    def test_original_engine_and_storage_are_not_reimplemented(self):
        flow = (ROOT/'ytcomment/workflow.py').read_text(encoding='utf-8')
        self.assertIn('Engine(', flow)
        self.assertIn('engine.preflight(', flow)
        self.assertIn('self.engine.publish(', flow)
        self.assertIn('engine.verify_history(', flow)
        self.assertNotIn('from PySide6', flow)

    def test_main_does_not_shadow_storage_state(self):
        # A local import of State makes every State(...) in main() local,
        # including the normal-launch branch where it is not initialized.
        fn = next(n for n in self.ui.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        local_imports = [a.asname or a.name for n in ast.walk(fn)
                         if isinstance(n, ast.ImportFrom) for a in n.names]
        local_assigns = [n.id for x in ast.walk(fn)
                         if isinstance(x, (ast.Assign, ast.AnnAssign))
                         for n in (x.targets if isinstance(x, ast.Assign) else [x.target])
                         if isinstance(n, ast.Name)]
        self.assertNotIn('State', local_imports)
        self.assertNotIn('State', local_assigns)

    def test_unified_screen_and_account_actions_present(self):
        self.assertIn('def _build_import_inline', self.ui_source)
        self.assertIn('def switch_profile', self.ui_source)
        self.assertIn('def add_account', self.ui_source)
        self.assertIn('self.flow.publish_approved', self.ui_source)
        self.assertNotIn('self.addSubInterface(self.import_page', self.ui_source)
        self.assertNotIn("label('Редактор пары'", self.ui_source)

    def test_gui_imports_compile_without_optional_dependencies(self):
        compile(self.ui_source, 'qt_gui.py', 'exec')

if __name__ == '__main__': unittest.main()
