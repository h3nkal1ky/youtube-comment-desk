import copy
import tempfile
import unittest
from pathlib import Path
from ytcomment.api import Channel
from ytcomment.storage import EncryptedFiles

CHANNEL, OWNER, OTHER = 'UC' + 'x' * 22, 'UC' + 'o' * 22, 'UC' + 'y' * 22
A, B, C = 'AAAAAAAAAAA', 'BBBBBBBBBBB', 'CCCCCCCCCCC'


def comment(cid, author=OTHER, parent=None):
    snippet = {'authorDisplayName': 'Same display name', 'publishedAt': '2026-01-01T00:00:00Z'}
    if author is not None:
        snippet['authorChannelId'] = {'value': author}
    if parent:
        snippet['parentId'] = parent
    return {'id': cid, 'snippet': snippet}


def thread(tid='T1', author=OTHER, video=A, replies=0):
    return {'id': tid, 'snippet': {'videoId': video, 'channelId': OWNER, 'topLevelComment': comment('C' + tid, author),
                                  'totalReplyCount': replies, 'canReply': True}}


def page(items, token=None, total=None):
    result = {'items': items}
    if token is not None:
        result['nextPageToken'] = token
    if total is not None:
        result['pageInfo'] = {'totalResults': total}
    return result


class FakeAPI:
    project = 'test-project'
    def __init__(self):
        self.actor, self.sent, self.calls = CHANNEL, [], []
        self.threads, self.threads_relevance, self.replies, self.videos = {}, {}, {}, {}
        self.missing, self.missing_owners = set(), set()
        self.insert_error = self.insert_hook = None
        self.insert_response = None
        self.saved_comments = {}

    def channel(self):
        self.calls.append(('channel',))
        return Channel(self.actor, 'Test channel')

    def video(self, video_id):
        self.calls.append(('video', video_id))
        if video_id in self.missing:
            return None
        return copy.deepcopy(self.videos.get(video_id, {'id': video_id, 'snippet': {'channelId': OWNER, 'title': 'Title'},
                   'status': {'privacyStatus': 'public', 'uploadStatus': 'processed'}, 'contentDetails': {}}))

    def owner_exists(self, owner):
        self.calls.append(('owner', owner))
        return owner not in self.missing_owners

    def _page(self, store, kind, rid, token):
        self.calls.append((kind, rid, token))
        value = store.get((rid, token), page([]))
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def threads_page(self, vid, token=None, order="time"):
        if order not in {"time", "relevance"}:
            raise ValueError("Unknown order")
        source = self.threads if order == "time" else self.threads_relevance
        return self._page(source, 'threads', vid, token)

    def replies_page(self, parent, token=None):
        return self._page(self.replies, 'replies', parent, token)

    def comment_by_id(self, comment_id):
        self.calls.append(('comment_by_id', comment_id))
        value = self.saved_comments.get(comment_id)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def insert(self, vid, text, owner):
        self.calls.append(('insert', vid))
        self.sent.append((vid, text, owner))
        if self.insert_hook:
            self.insert_hook()
        if self.insert_error:
            raise self.insert_error
        return copy.deepcopy(self.insert_response) if self.insert_response is not None else {'snippet': {'topLevelComment': {'id': 'POSTED.' + vid}}}

    def persist_credentials(self):
        pass


class TestProtector:
    """Only a unit-test fixture. The app has no plaintext/insecure storage mode."""
    def protect(self, data):
        return b'TEST:' + data[::-1]
    def unprotect(self, data):
        if not data.startswith(b'TEST:'):
            raise ValueError('fixture')
        return data[5:][::-1]


class TempCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.files = EncryptedFiles(self.path / 'store', TestProtector())
    def file(self, text, name='input.txt'):
        path = self.path / name
        path.write_text(text, encoding='utf-8')
        return path
