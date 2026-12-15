"""2.6.6: verified links are accessible from Publications without an active batch."""
import ast
import unittest
from pathlib import Path
from helpers import CHANNEL, OTHER, A, B, C, TempCase
from ytcomment.models import comment_url
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow


ROOT = Path(__file__).resolve().parents[1]


class MainPageLinksStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = __import__('ui_source').sources()
        cls.module = ast.parse(cls.source)
        cls.gui = next(x for x in cls.module.body if isinstance(x, ast.ClassDef) and x.name == 'DeskWindow')

    def method_source(self, name):
        method = next(x for x in ast.walk(self.module) if isinstance(x, ast.FunctionDef) and x.name == name)
        return ast.get_source_segment(self.source, method)

    def test_main_page_contains_copy_and_download_actions(self):
        source = self.method_source('_build_plan')
        self.assertIn("self.action_button('Скопировать все ссылки', self.copy_verified_links)", source)
        self.assertIn("self.action_button('Скачать links.txt', self.export_verified_links)", source)
        self.assertIn('self.links_count_label', source)

    def test_history_does_not_duplicate_export_buttons(self):
        source = self.method_source('_build_history')
        self.assertNotIn('self.copy_verified_links', source)
        self.assertNotIn('self.export_verified_links', source)
        self.assertIn('self.check_history', source)  # optional older-history check remains

    def test_buttons_require_verified_links_but_not_loaded_txt(self):
        source = self.method_source('refresh_controls')
        self.assertIn('has_verified_links = bool(self.verified_links())', source)
        self.assertIn('self.copy_all_links_btn.setEnabled(active and has_verified_links)', source)
        self.assertIn('self.download_links_btn.setEnabled(active and has_verified_links)', source)
        self.assertNotIn('self.flow.plan_activated and has_verified_links', source)

    def test_ui_uses_existing_core_export_no_extra_api_call(self):
        self.assertIn('return self.flow.verified_links()', self.method_source('verified_links'))
        self.assertIn("QApplication.clipboard().setText('\\n'.join(links))", self.method_source('copy_verified_links'))
        self.assertIn('Path(name).write_text', self.method_source('export_verified_links'))


class CoreLinksAcrossBatches(TempCase):
    def test_only_confirmed_active_channel_links_without_active_plan(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'CID_A')
        state.note_verification(CHANNEL, A, 'found', 'commentVerified')
        state.record(CHANNEL, B, 'sent', 'CID_B')
        state.note_verification(CHANNEL, B, 'found', 'commentVerified')
        state.record(OTHER, C, 'sent', 'OTHER_C')
        state.note_verification(OTHER, C, 'found', 'commentVerified')
        flow = CommentWorkflow(self.files, state, expected_channel_id=CHANNEL)
        self.assertFalse(flow.plan_activated)
        self.assertCountEqual(flow.verified_links(), [comment_url(A, 'CID_A'), comment_url(B, 'CID_B')])
        state.note_verification(CHANNEL, B, 'missing', 'commentNotFound')
        self.assertEqual(flow.verified_links(), [comment_url(A, 'CID_A')])
        self.assertFalse(flow.plan_activated)

if __name__ == '__main__':
    unittest.main()
