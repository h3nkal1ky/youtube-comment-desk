import threading
import time
import unittest
from unittest.mock import patch
from helpers import *
from ytcomment.api import ApiError, ApiTransportError
from ytcomment.scanner import CommentScanner, ScanIncomplete, StopRequested
from ytcomment.engine import Engine, history_status
from ytcomment.models import Job
from ytcomment.storage import State, QuotaExceeded


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.api, self.stop = FakeAPI(), threading.Event()
        self.scanner = CommentScanner(lambda cost, fn, *args: fn(*args), self.api, CHANNEL, self.stop)

    def test_finds_manual_top_level_comment(self):
        self.api.threads[A, None] = page([thread(author=CHANNEL)])
        found = self.scanner.find(A)
        self.assertEqual(found.comment_id, 'CT1')
        self.assertFalse(found.is_reply)

    def test_walks_every_thread_page(self):
        self.api.threads[A, None] = page([thread('1')], 'page2')
        self.api.threads[A, 'page2'] = page([thread('2', CHANNEL)])
        self.assertEqual(self.scanner.find(A).comment_id, 'C2')
        self.assertEqual(self.scanner.pages, 2)

    def test_display_name_does_not_identify_author(self):
        self.api.threads[A, None] = page([thread()])
        self.assertIsNone(self.scanner.find(A))

    def test_all_replies_not_embedded_sample(self):
        data = thread(replies=2)
        data['replies'] = {'comments': [comment('R1', parent='CT1')]}
        self.api.threads[A, None] = page([data])
        self.api.replies['CT1', None] = page([comment('R1', parent='CT1')], 'r2')
        self.api.replies['CT1', 'r2'] = page([comment('R2', CHANNEL, 'CT1')])
        found = self.scanner.find(A)
        self.assertEqual(found.comment_id, 'R2')
        self.assertTrue(found.is_reply)
        self.assertEqual(self.scanner.pages, 3)

    def test_top_level_pages_scanned_before_expensive_replies(self):
        self.api.threads[A, None] = page([thread('1', replies=999)], 'p2')
        self.api.threads[A, 'p2'] = page([thread('2', CHANNEL)])
        self.assertEqual(self.scanner.find(A).comment_id, 'C2')
        self.assertFalse(any(c[0] == 'replies' for c in self.api.calls))

    def test_author_missing_blocks(self):
        self.api.threads[A, None] = page([thread(author=None)])
        with self.assertRaisesRegex(ScanIncomplete, 'authorUnknown'):
            self.scanner.find(A)

    def test_page_limit_is_not_no_match(self):
        self.scanner.max_pages = 1
        self.api.threads[A, None] = page([thread()], 'next')
        with self.assertRaisesRegex(ScanIncomplete, 'pageLimit'):
            self.scanner.find(A)

    def test_page_limit_includes_replies(self):
        self.scanner.max_pages = 1
        self.api.threads[A, None] = page([thread(replies=1)])
        with self.assertRaisesRegex(ScanIncomplete, 'pageLimit'):
            self.scanner.find(A)

    def test_pagination_loop_blocks(self):
        self.api.threads[A, None] = page([thread('1')], 'p')
        self.api.threads[A, 'p'] = page([thread('2')], 'p')
        with self.assertRaisesRegex(ScanIncomplete, 'paginationLoop'):
            self.scanner.find(A)

    def test_empty_intermediate_page_blocks(self):
        self.api.threads[A, None] = page([], 'p')
        with self.assertRaises(ScanIncomplete):
            self.scanner.find(A)

    def test_missing_items_blocks(self):
        self.api.threads[A, None] = {'unexpected': []}
        with self.assertRaises(ScanIncomplete):
            self.scanner.find(A)

    def test_incomplete_reply_count_blocks(self):
        self.api.threads[A, None] = page([thread(replies=2)])
        self.api.replies['CT1', None] = page([comment('R1', parent='CT1')])
        with self.assertRaisesRegex(ScanIncomplete, 'incompleteReplies'):
            self.scanner.find(A)

    def test_reported_total_without_all_pages_blocks(self):
        self.api.threads[A, None] = page([thread()], total=5)
        with self.assertRaisesRegex(ScanIncomplete, 'incompletePages'):
            self.scanner.find(A)

    def test_repeated_comment_across_pages_blocks(self):
        self.api.threads[A, None] = page([thread()], 'p2')
        self.api.threads[A, 'p2'] = page([thread()])
        with self.assertRaises(ScanIncomplete):
            self.scanner.find(A)

    def test_wrong_video_blocks(self):
        self.api.threads[A, None] = page([thread(video=B)])
        with self.assertRaisesRegex(ScanIncomplete, 'wrongVideo'):
            self.scanner.find(A)

    def test_wrong_reply_parent_blocks(self):
        self.api.threads[A, None] = page([thread(replies=1)])
        self.api.replies['CT1', None] = page([comment('R1', CHANNEL, 'OTHER_PARENT')])
        with self.assertRaisesRegex(ScanIncomplete, 'wrongReplyParent'):
            self.scanner.find(A)

    def test_can_reply_false_does_not_mean_no_top_level_permission(self):
        item = thread()
        item['snippet']['canReply'] = False
        self.api.threads[A, None] = page([item])
        self.assertIsNone(self.scanner.find(A))

    def test_cancel_never_returns_no_match(self):
        self.stop.set()
        with self.assertRaises(StopRequested):
            self.scanner.find(A)
        self.assertFalse(self.api.calls)

    def test_empty_visible_comments_is_complete(self):
        self.assertIsNone(self.scanner.find(A))
        self.assertEqual(self.scanner.pages, 1)

    def test_invalid_page_token_blocks(self):
        self.api.threads[A, None] = {'items': [], 'nextPageToken': 123}
        with self.assertRaises(ScanIncomplete):
            self.scanner.find(A)


