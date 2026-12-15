"""Exhaustive visible-comment scan; incomplete evidence never means no duplicate."""
from dataclasses import dataclass
from .models import CHANNEL_ID, COMMENT_ID


class ScanIncomplete(Exception):
    pass


class StopRequested(Exception):
    pass


@dataclass(frozen=True)
class FoundComment:
    comment_id: str
    published_at: str
    is_reply: bool


class CommentScanner:
    def __init__(self, read, api, channel_id, stop, max_pages=500, progress=None, threads_order="time"):
        if type(max_pages) is not int or not 1 <= max_pages <= 10000:
            raise ValueError('Лимит поиска: от 1 до 10 000 страниц на видео')
        if threads_order not in {"time", "relevance"}:
            raise ValueError("Unsupported comment thread ordering")
        self.read, self.api, self.channel_id, self.stop = read, api, channel_id, stop
        self.threads_order = threads_order
        self.max_pages, self.pages, self.progress = max_pages, 0, progress or (lambda n: None)
        self.comment_ids = set()
        self.thread_ids = set()

    def _pages(self, method, resource_id):
        token, seen_tokens, seen_count, expected_total = None, set(), 0, 0
        while True:
            if self.stop.is_set():
                raise StopRequested()
            if self.pages >= self.max_pages:
                raise ScanIncomplete('pageLimit')
            self.pages += 1
            data = self.read(1, method, resource_id, token)
            self.progress(self.pages)
            if self.stop.is_set():
                raise StopRequested()
            if not isinstance(data, dict) or not isinstance(data.get('items'), list):
                raise ScanIncomplete('malformedPage')
            items = data['items']
            if len(items) > 100:
                raise ScanIncomplete('malformedPage')
            info = data.get('pageInfo', {})
            if not isinstance(info, dict):
                raise ScanIncomplete('malformedPage')
            total = info.get('totalResults', 0)
            if type(total) is not int or total < 0:
                raise ScanIncomplete('malformedPage')
            expected_total = max(expected_total, total)
            seen_count += len(items)
            next_token = data.get('nextPageToken')
            if next_token is not None and (not isinstance(next_token, str) or not next_token or len(next_token) > 4096):
                raise ScanIncomplete('invalidPageToken')
            if next_token and (not items or next_token in seen_tokens):
                raise ScanIncomplete('paginationLoop')
            yield items
            if not next_token:
                if seen_count < expected_total:
                    raise ScanIncomplete('incompletePages')
                return
            seen_tokens.add(next_token)
            token = next_token

    def _comment(self, comment, parent=None):
        if not isinstance(comment, dict) or not isinstance(comment.get('snippet'), dict):
            raise ScanIncomplete('malformedComment')
        comment_id, snippet = comment.get('id'), comment['snippet']
        if not isinstance(comment_id, str) or not COMMENT_ID.fullmatch(comment_id):
            raise ScanIncomplete('invalidCommentId')
        if comment_id in self.comment_ids:
            raise ScanIncomplete('duplicatePageItem')
        self.comment_ids.add(comment_id)
        if parent is not None and snippet.get('parentId') != parent:
            raise ScanIncomplete('wrongReplyParent')
        author = snippet.get('authorChannelId')
        author_id = author.get('value') if isinstance(author, dict) else None
        if not isinstance(author_id, str) or not CHANNEL_ID.fullmatch(author_id):
            # Google may omit identity for some comments. Do not guess from display names.
            raise ScanIncomplete('authorUnknown')
        if author_id == self.channel_id:
            published = snippet.get('publishedAt', '')
            published = published if isinstance(published, str) and len(published) <= 64 else ''
            return FoundComment(comment_id, published, parent is not None)
        return None

    def find(self, video_id):
        reply_tasks, thread_ids = [], self.thread_ids
        # Search all top-level pages first. Replies are fetched completely, not from
        # the limited embedded replies sample in commentThreads.list.
        # When the time-ordered pages overlap, a fresh relevance-ordered scan
        # may provide a consistent full pass. Never silently ignore duplicates.
        def threads(video_id, token):
            return self.api.threads_page(video_id, token, self.threads_order)

        for items in self._pages(threads, video_id):
            for thread in items:
                if not isinstance(thread, dict) or not isinstance(thread.get('snippet'), dict):
                    raise ScanIncomplete('malformedThread')
                thread_id, snippet = thread.get('id'), thread['snippet']
                if not isinstance(thread_id, str) or not thread_id or thread_id in thread_ids:
                    raise ScanIncomplete('duplicateThread')
                thread_ids.add(thread_id)
                if snippet.get('videoId') != video_id:
                    raise ScanIncomplete('wrongVideo')
                top = snippet.get('topLevelComment')
                found = self._comment(top)
                if found:
                    return found
                count = snippet.get('totalReplyCount')
                if type(count) is not int or count < 0:
                    raise ScanIncomplete('unknownReplyCount')
                if count:
                    reply_tasks.append((top['id'], count))
        for parent, expected in reply_tasks:
            count = 0
            for items in self._pages(self.api.replies_page, parent):
                for comment in items:
                    found = self._comment(comment, parent)
                    if found:
                        return found
                    count += 1
            if count < expected:
                raise ScanIncomplete('incompleteReplies')
        return None
