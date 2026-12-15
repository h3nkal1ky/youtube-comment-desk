"""Google OAuth and API adapter. No automatic retries and no raw HTTP errors."""
import json
import re
import socket
from socketserver import TCPServer
import threading
import time
import webbrowser
from urllib.parse import parse_qs, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
from wsgiref.util import request_uri
from dataclasses import dataclass
from .models import CHANNEL_ID
from .security import Vault

SCOPES = ['https://www.googleapis.com/auth/youtube.force-ssl']


class ApiError(Exception):
    def __init__(self, status, reason):
        self.status = int(status)
        self.reason = reason if isinstance(reason, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', reason) else 'apiError'
        super().__init__(f'YouTube API: {self.reason} (HTTP {self.status})')


class ApiTransportError(Exception):
    pass


class ApiProtocolError(Exception):
    pass


@dataclass(frozen=True)
class Channel:
    id: str
    title: str


def client_config(path):
    with path.open(encoding='utf-8-sig') as stream:
        data = json.load(stream)
    config = data.get('installed', {}) if isinstance(data, dict) else {}
    if not config.get('client_id') or not config.get('client_secret'):
        raise ValueError('Нужен credentials.json типа OAuth Desktop app')
    if config.get('auth_uri') not in {'https://accounts.google.com/o/oauth2/auth', 'https://accounts.google.com/o/oauth2/v2/auth'} or config.get('token_uri') != 'https://oauth2.googleapis.com/token':
        raise ValueError('Нестандартные адреса OAuth в credentials.json')
    return data


def forget_login(path, profile_id=None):
    client = client_config(path)['installed']['client_id']
    Vault(client + ('::' + profile_id if profile_id and profile_id != 'legacy' else '')).delete()



class OAuthCancelled(Exception):
    """User intentionally cancelled an unfinished browser authorization."""


class _SilentOAuthHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        # Do not leak one-time authorization codes to a console or log file.
        pass


class _LoopbackOAuthServer(WSGIServer):
    allow_reuse_address = False

    def server_bind(self):
        # Use the exclusive bind flag on Windows to avoid local port hijacking.
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # The endpoint is a numeric loopback address. Avoid slow reverse DNS.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()


class _OAuthCallback:
    def __init__(self, state):
        self.state = state
        self.response = None
        self.error = None

    def __call__(self, environ, start_response):
        url = request_uri(environ)
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        if (environ.get('REQUEST_METHOD') != 'GET' or parsed.path != '/' or
                query.get('state', [None])[0] != self.state or
                not ('code' in query or 'error' in query)):
            start_response('400 Bad Request', [('Content-Type', 'text/plain; charset=utf-8')])
            return [b'Invalid authorization response. Return to the application.']
        if 'error' in query:
            self.error = query['error'][0]
            message = b'Authorization cancelled or denied. Return to the application.'
        else:
            self.response = url
            message = b'Authorization complete. You may return to YouTube Comment Desk.'
        start_response('200 OK', [('Content-Type', 'text/plain; charset=utf-8')])
        return [message]


def run_cancellable_oauth(flow, cancel_event=None, *, timeout_seconds=180,
                          open_browser=True):
    """OAuth loopback callback polling, abortable without waiting 180 seconds.

    The system browser is external; closing its tab provides no callback. The
    in-app Cancel button or the app's close button sets `cancel_event`.
    Uses PKCE (set by InstalledAppFlow) and validates OAuth state before token
    exchange. The local listener binds only to IPv4 loopback.
    """
    cancel = cancel_event if cancel_event is not None else threading.Event()
    if cancel.is_set():
        raise OAuthCancelled('Вход в Google отменён')
    callback = None
    with make_server('127.0.0.1', 0, lambda environ, start_response: [],
                     server_class=_LoopbackOAuthServer,
                     handler_class=_SilentOAuthHandler) as server:
        flow.redirect_uri = f'http://127.0.0.1:{server.server_port}/'
        auth_url, state = flow.authorization_url(access_type='offline',
                                                 prompt='select_account consent')
        callback = _OAuthCallback(state)
        server.set_app(callback)
        server.timeout = 0.2
        if cancel.is_set():
            raise OAuthCancelled('Вход в Google отменён')
        if open_browser and not webbrowser.open(auth_url, new=1, autoraise=True):
            raise ValueError('Не удалось открыть браузер для Google OAuth')
        deadline = time.monotonic() + timeout_seconds
        while callback.response is None and callback.error is None:
            if cancel.is_set():
                raise OAuthCancelled('Вход в Google отменён')
            if time.monotonic() >= deadline:
                raise ValueError('Время ожидания Google OAuth истекло. Повторите вход.')
            server.handle_request()
        if cancel.is_set():
            raise OAuthCancelled('Вход в Google отменён')
        if callback.error:
            if callback.error == 'access_denied':
                raise OAuthCancelled('Пользователь отказал в доступе Google')
            raise ValueError('Google OAuth вернул ошибку: ' + callback.error)
    # Keep OAuthlib's HTTPS expectation, as in InstalledAppFlow.run_local_server.
    flow.fetch_token(authorization_response=callback.response.replace('http://', 'https://', 1))
    if cancel.is_set():
        raise OAuthCancelled('Вход в Google отменён')
    return flow.credentials


def authorize(path, profile_id=None, cancel_event=None):
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build
    import httplib2
    config = client_config(path)
    installed = config['installed']
    vault = Vault(installed['client_id'] + ('::' + profile_id if profile_id and profile_id != 'legacy' else ''))
    saved = vault.load()
    credentials = Credentials.from_authorized_user_info(saved, SCOPES) if saved else None
    if credentials and credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except RefreshError:
            credentials = None
    if not credentials or not credentials.valid:
        flow = InstalledAppFlow.from_client_config(config, SCOPES, autogenerate_code_verifier=True)
        credentials = run_cancellable_oauth(flow, cancel_event=cancel_event)
    if cancel_event is not None and cancel_event.is_set():
        raise OAuthCancelled('Вход в Google отменён')
    vault.save(credentials.to_json())
    service = build('youtube', 'v3', http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=30)),
                    static_discovery=True, cache_discovery=False)
    return YouTubeAPI(service, installed.get('project_id') or installed['client_id'], credentials, vault)


class YouTubeAPI:
    def __init__(self, service, project, credentials=None, vault=None):
        self.service, self.project, self.credentials, self.vault = service, project, credentials, vault

    def _execute(self, request):
        from googleapiclient.errors import HttpError
        try:
            result = request.execute(num_retries=0)
        except HttpError as exc:
            try:
                reason = json.loads(exc.content)['error']['errors'][0]['reason']
            except (ValueError, KeyError, IndexError, TypeError):
                reason = 'apiError'
            raise ApiError(exc.resp.status, reason) from None
        except Exception as exc:
            raise ApiTransportError(type(exc).__name__) from None
        if not isinstance(result, dict):
            raise ApiProtocolError('invalidResponse')
        return result

    @staticmethod
    def _items(data):
        if not isinstance(data.get('items'), list):
            raise ApiProtocolError('missingItems')
        return data['items']

    def channel(self):
        data = self._execute(self.service.channels().list(part='snippet', mine=True, maxResults=50))
        items = self._items(data)
        if len(items) != 1 or data.get('nextPageToken'):
            raise ValueError('OAuth должен предоставлять ровно один YouTube-канал')
        try:
            if not CHANNEL_ID.fullmatch(items[0]['id']):
                raise ValueError()
            return Channel(items[0]['id'], items[0]['snippet']['title'])
        except (ValueError, TypeError, KeyError) as exc:
            raise ApiProtocolError('invalidChannel') from exc

    def video(self, video_id):
        data = self._execute(self.service.videos().list(part='snippet,status,contentDetails', id=video_id))
        items = self._items(data)
        if not items:
            return None
        if len(items) != 1 or not isinstance(items[0], dict) or items[0].get('id') != video_id:
            raise ApiProtocolError('invalidVideo')
        return items[0]

    def owner_exists(self, channel_id):
        data = self._execute(self.service.channels().list(part='id', id=channel_id))
        items = self._items(data)
        if not items:
            return False
        if len(items) != 1 or not isinstance(items[0], dict) or items[0].get('id') != channel_id:
            raise ApiProtocolError('invalidOwner')
        return True

    def threads_page(self, video_id, page_token=None, order="time"):
        if order not in {"time", "relevance"}:
            raise ValueError("Unsupported comment thread ordering")
        args = dict(part='snippet', videoId=video_id, maxResults=100, order=order, textFormat='plainText')
        if page_token is not None:
            args['pageToken'] = page_token
        return self._execute(self.service.commentThreads().list(**args))

    def replies_page(self, parent_id, page_token=None):
        args = dict(part='snippet', parentId=parent_id, maxResults=100, textFormat='plainText')
        if page_token is not None:
            args['pageToken'] = page_token
        return self._execute(self.service.comments().list(**args))

    def comment_by_id(self, comment_id):
        """Retrieve just the recorded comment; never enumerate a video's threads."""
        data = self._execute(self.service.comments().list(
            part='snippet', id=comment_id, textFormat='plainText'))
        items = self._items(data)
        if not items:
            return None
        if len(items) != 1 or not isinstance(items[0], dict):
            raise ApiProtocolError('invalidCommentResponse')
        return items[0]

    def insert(self, video_id, text, owner_channel):
        return self._execute(self.service.commentThreads().insert(part='snippet', body={'snippet': {
            'videoId': video_id, 'channelId': owner_channel, 'topLevelComment': {'snippet': {'textOriginal': text}}}}))

    def persist_credentials(self):
        if self.credentials is not None:
            self.vault.save(self.credentials.to_json())
