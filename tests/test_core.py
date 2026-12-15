import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from helpers import *
from ytcomment.api import YouTubeAPI, ApiError, ApiTransportError, client_config
from ytcomment.cli import main
from ytcomment.models import *
from ytcomment.security import DPAPI, WindowsVault
from ytcomment.storage import State, InstanceLock, QuotaExceeded, MAGIC


class InputTests(TempCase):
    def test_urls(self):
        for url in [A, f'https://youtu.be/{A}?t=20', f'https://m.youtube.com/watch?v={A}', f'https://youtube.com/shorts/{A}', f'https://youtube.com/live/{A}', f'https://youtube.com/embed/{A}']:
            self.assertEqual(video_id_from_url(url), A)

    def test_bad_urls(self):
        for url in [f'https://youtube.com.evil.test/watch?v={A}', f'https://youtube.com@evil.test/watch?v={A}', f'file://youtube.com/watch?v={A}', f'https://youtube.com/watch?v={A}&v={B}', 'bad']:
            with self.assertRaises(ValueError):
                video_id_from_url(url)

    def test_csv_multiline_bom(self):
        path = self.file(f'\ufeffurl,comment\n{A},"Спасибо, автор!\nВторая строка"\n', 'plan.csv')
        self.assertEqual(read_jobs(path), [Job(A, 'Спасибо, автор!\nВторая строка')])

    def test_csv_windows_crlf_inside_quoted_comment(self):
        # Explicit CRLF bytes make this regression test run on Linux/macOS too.
        path = self.path / 'windows.csv'
        path.write_bytes(f'\ufeffurl,comment\r\n{A},"Первая\r\nВторая"\r\n'.encode('utf-8'))
        self.assertEqual(read_jobs(path), [Job(A, 'Первая\nВторая')])

    def test_csv_legacy_cr_inside_quoted_comment(self):
        path = self.path / 'legacy.csv'
        path.write_bytes(f'url,comment\r{A},"Первая\rВторая"\r'.encode('utf-8'))
        self.assertEqual(read_jobs(path), [Job(A, 'Первая\nВторая')])

    def test_json_and_tsv(self):
        for name, text in [('plan.json', json.dumps([{'video_id': A, 'comment': 'text'}])), ('plan.tsv', f'url\tcomment\n{A}\ttext\n')]:
            self.assertEqual(read_jobs(self.file(text, name)), [Job(A, 'text')])

    def test_plain_pair_order_quotes_and_blanks(self):
        comments = self.file('\n #Первый, текст\n\n"Второй"\n', 'comments.txt')
        urls = self.file(f'{A}\n{B}\n\n', 'links.txt')
        self.assertEqual(read_paired_jobs(comments, urls), [Job(A, '#Первый, текст'), Job(B, '"Второй"')])
        self.assertEqual(read_text_list(comments).blank_lines, 2)

    def test_utf16_and_crlf(self):
        comments, urls = self.path / 'comments.txt', self.path / 'links.txt'
        comments.write_bytes('Первый\r\nВторой\r\n'.encode('utf-16'))
        urls.write_bytes(f'{A}\r\n{B}\r\n'.encode('utf-8-sig'))
        self.assertEqual(len(read_paired_jobs(comments, urls)), 2)

    def test_mismatch(self):
        with self.assertRaisesRegex(ValueError, 'Количество не совпадает'):
            read_paired_jobs(self.file('one\n', 'comments.txt'), self.file(f'{A}\n{B}', 'links.txt'))

    def test_duplicate_reports_original_line(self):
        with self.assertRaisesRegex(ValueError, 'строках 1 и 3'):
            read_paired_jobs(self.file('one\ntwo', 'comments.txt'), self.file(f'{A}\n\nhttps://youtu.be/{A}', 'links.txt'))

    def test_invalid_comment_reports_line(self):
        with self.assertRaisesRegex(ValueError, 'строка 3'):
            read_paired_jobs(self.file('one\n\n\x00bad', 'comments.txt'), self.file(f'{A}\n{B}', 'links.txt'))

    def test_same_file_rejected(self):
        path = self.file(A)
        with self.assertRaises(ValueError):
            read_paired_jobs(path, path)

    def test_invalid_encoding(self):
        path = self.path / 'comments.txt'
        path.write_bytes('Привет'.encode('cp1251'))
        with self.assertRaisesRegex(ValueError, 'UTF-8'):
            read_text_list(path)

    def test_empty_and_limit(self):
        with self.assertRaises(ValueError):
            read_text_list(self.file('\n   \n'))
        with patch('ytcomment.models.MAX_INPUT', 2):
            with self.assertRaises(ValueError):
                read_text_list(self.file('large'))
        with self.assertRaises(ValueError):
            Job(A, 'x' * 10001)

    def test_old_sent_import(self):
        path = self.file(f'channel_id,video_id,comment_id,published_at_utc\n{CHANNEL},{A},OLD,2026-01-01\n', 'sent.csv')
        self.assertEqual(read_results(path)[0]['status'], 'sent')

    def test_result_roundtrip_and_links(self):
        row = dict(channel_id=CHANNEL, video_id=A, status='sent', comment_id='C.1', code='foundOnYouTube', published_at_utc='2026-01-01')
        for ext in ['json', 'csv']:
            path = self.path / ('results.' + ext)
            export_results(path, [row])
            self.assertEqual(read_results(path), [row])
        path = self.path / 'links.txt'
        export_results(path, [row])
        self.assertIn('lc=C.1', path.read_text())
        with self.assertRaises(FileExistsError):
            export_results(path, [row])


class StorageTests(TempCase):
    def test_original_v21_format_compatibility(self):
        # The original format is version 2 + the exact DPAPI header and keys.
        payload = {'version': 2, 'records': {f'{CHANNEL}/{A}': dict(channel_id=CHANNEL, video_id=A, status='sent',
                   comment_id='OLD', published_at_utc='2026-01-01', code='')},
                   'events': [], 'blacklist': {'videos': [], 'channels': []}, 'quota': {}}
        raw = b'YTCD-DPAPI-2\x00' + self.files.protector.protect(json.dumps(payload).encode())
        (self.files.directory / 'state.dpapi').write_bytes(raw)
        self.assertEqual(State(self.files).get(CHANNEL, A)['comment_id'], 'OLD')
        self.files.write('plan.dpapi', {'version': 1, 'jobs': [{'video_id': A, 'comment': 'old'}]})
        self.assertEqual(self.files.load_plan(), [Job(A, 'old')])

    def test_inflight_recovers_unknown(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'inflight')
        self.assertEqual(State(self.files).get(CHANNEL, A)['status'], 'unknown')

    def test_corrupt_history_not_reset(self):
        path = self.files.directory / 'state.dpapi'
        path.write_bytes(b'broken')
        with self.assertRaises(ValueError):
            State(self.files)
        self.assertEqual(path.read_bytes(), b'broken')

    def test_missing_state_with_links_blocks(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'C')
        (self.files.directory / 'state.dpapi').unlink()
        with self.assertRaises(ValueError):
            State(self.files)

    def test_links_rebuilt(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'C')
        (self.files.directory / 'comment_links.dpapi').write_bytes(b'broken')
        State(self.files)
        self.assertIn('lc=C', self.files.read('comment_links.dpapi')['links'][0]['url'])

    def test_failed_atomic_replace_preserves_old_journal(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'inflight')
        raw = (self.files.directory / 'state.dpapi').read_bytes()
        with patch('ytcomment.storage.os.replace', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                state.record(CHANNEL, A, 'sent', 'NEW')
        self.assertEqual((self.files.directory / 'state.dpapi').read_bytes(), raw)
        self.assertFalse(list(self.files.directory.glob('.encrypted-*')))

    def test_crypto_failure_before_disk_write(self):
        with patch.object(self.files.protector, 'protect', side_effect=OSError('crypto')):
            with self.assertRaises(OSError):
                self.files.save_plan([Job(A, 'secret')])
        self.assertFalse(list(self.files.directory.iterdir()))

    def test_import_preserves_sent_and_unknown(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'sent', 'C')
        state.record(CHANNEL, B, 'unknown')
        state.import_results([dict(state.get(CHANNEL, vid), status='failed') for vid in [A, B]])
        self.assertEqual(state.get(CHANNEL, A)['status'], 'sent')
        self.assertEqual(state.get(CHANNEL, B)['status'], 'unknown')

    def test_import_validates_before_mutation(self):
        state = State(self.files)
        with self.assertRaises(ValueError):
            state.import_results([dict(channel_id=CHANNEL, video_id=A, status='sent'), {}])
        self.assertFalse(state.records)

    def test_explicit_unknown_resolution(self):
        state = State(self.files)
        state.record(CHANNEL, A, 'unknown')
        state.resolve(CHANNEL, A, 'retry')
        self.assertEqual(state.get(CHANNEL, A)['status'], 'failed')
        with self.assertRaises(ValueError):
            state.resolve(CHANNEL, A, 'retry')

    def test_quota_reset_pacific_time(self):
        before, after = datetime(2026, 11, 22, 7, 59, tzinfo=timezone.utc), datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
        state = State(self.files)
        state.spend('p', 50, 50, before)
        self.assertEqual(State(self.files).remaining('p', 50, before), 0)
        with self.assertRaises(QuotaExceeded):
            state.spend('p', 1, 50, before)
        self.assertEqual(state.remaining('p', 50, after), 50)
        self.assertEqual(state.remaining('other', 50, before), 50)

    def test_process_lock(self):
        script = 'from ytcomment.storage import InstanceLock; from pathlib import Path; import sys\nwith InstanceLock(Path(sys.argv[1])): pass'
        with InstanceLock(self.path):
            result = subprocess.run([sys.executable, '-c', script, str(self.path)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        result = subprocess.run([sys.executable, '-c', script, str(self.path)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class CLITests(TempCase):
    def test_dry_run_pair_is_offline(self):
        comments, urls = self.file('first\nsecond', 'comments.txt'), self.file(f'{A}\n{B}', 'links.txt')
        with patch('ytcomment.cli.authorize') as auth, patch('ytcomment.cli.default_data_dir') as store, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--comments-file', str(comments), '--urls-file', str(urls), '--dry-run']), 0)
            auth.assert_not_called(); store.assert_not_called()

    def test_missing_pair_before_storage(self):
        with patch('ytcomment.cli.default_data_dir') as store, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(['--comments-file', 'missing.txt']), 1)
            store.assert_not_called()

    def test_bad_pair_before_auth(self):
        comments, urls = self.file('one', 'comments.txt'), self.file(f'{A}\n{B}', 'links.txt')
        with patch('ytcomment.cli.authorize') as auth, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(['--comments-file', str(comments), '--urls-file', str(urls)]), 1)
            auth.assert_not_called()

    def test_mutually_exclusive_sources(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--input', 'a.csv', '--comments-file', 'b.txt'])


@unittest.skipUnless(__import__('importlib').util.find_spec('googleapiclient'), 'Google API client not installed in offline test environment')
class AdapterTests(TempCase):
    def test_thread_request_paginates_and_returns_authors(self):
        service = Mock()
        service.commentThreads.return_value.list.return_value.execute.return_value = {'items': []}
        api = YouTubeAPI(service, 'p')
        api.threads_page(A, 'TOKEN')
        args = service.commentThreads.return_value.list.call_args.kwargs
        self.assertEqual(args['part'], 'snippet')
        self.assertEqual(args['pageToken'], 'TOKEN')
        self.assertEqual(args['maxResults'], 100)
        self.assertNotIn('searchTerms', args)

    def test_relevance_fallback_uses_supported_youtube_order(self):
        service = Mock()
        service.commentThreads.return_value.list.return_value.execute.return_value = {'items': []}
        api = YouTubeAPI(service, 'p')
        api.threads_page(A, order='relevance')
        self.assertEqual(service.commentThreads.return_value.list.call_args.kwargs['order'], 'relevance')
        with self.assertRaises(ValueError):
            api.threads_page(A, order='invalid')

    def test_replies_parent_and_pagination(self):
        service = Mock()
        service.comments.return_value.list.return_value.execute.return_value = {'items': []}
        YouTubeAPI(service, 'p').replies_page('TOP', 'TOKEN')
        args = service.comments.return_value.list.call_args.kwargs
        self.assertEqual(args['parentId'], 'TOP')
        self.assertEqual(args['pageToken'], 'TOKEN')

    def test_insert_body_and_no_retries(self):
        service = Mock()
        service.commentThreads.return_value.insert.return_value.execute.return_value = {}
        YouTubeAPI(service, 'p').insert(A, 'text', OWNER)
        request = service.commentThreads.return_value.insert
        self.assertEqual(request.call_args.kwargs['body']['snippet']['channelId'], OWNER)
        request.return_value.execute.assert_called_once_with(num_retries=0)

    def test_network_errors_sanitized(self):
        request = Mock()
        request.execute.side_effect = TimeoutError('SECRET OAuth url')
        with self.assertRaises(ApiTransportError) as caught:
            YouTubeAPI(Mock(), 'p')._execute(request)
        self.assertNotIn('SECRET', str(caught.exception))
        self.assertEqual(ApiError(400, 'secret?token=abc').reason, 'apiError')

    def test_non_google_oauth_rejected(self):
        path = self.file(json.dumps({'installed': dict(client_id='id', client_secret='secret', auth_uri='https://evil.test', token_uri='https://evil.test')}), 'credentials.json')
        with self.assertRaises(ValueError):
            client_config(path)

    def test_offline_discovery_accepts_new_requests(self):
        from googleapiclient.discovery import build
        from google.auth.credentials import AnonymousCredentials
        service = build('youtube', 'v3', credentials=AnonymousCredentials(), static_discovery=True, cache_discovery=False)
        api = YouTubeAPI(service, 'p')
        requests = []
        api._execute = lambda req: requests.append(req) or {'items': []}
        api.threads_page(A, 'TOKEN'); api.replies_page('COMMENT', 'TOKEN'); api.video(A); api.owner_exists(OWNER)
        self.assertEqual(len(requests), 4)
        self.assertTrue(all(req.method == 'GET' for req in requests))


class VaultTests(unittest.TestCase):
    def fake(self):
        vault = WindowsVault.__new__(WindowsVault)
        vault.target, data = 'test', {}
        vault._read = data.get
        vault._write = lambda name, value: data.__setitem__(name, value)
        vault._delete = lambda name: data.pop(name, None)
        return vault, data

    def test_chunked_token_generations(self):
        vault, data = self.fake()
        value = {'refresh_token': 'x' * 9000}
        vault.save(json.dumps(value))
        self.assertEqual(vault.load(), value)
        self.assertTrue(all(len(v) <= 2000 for v in data.values()))
        vault.save(json.dumps({'refresh_token': 'new'}))
        self.assertEqual(len(data), 2)

    def test_failed_commit_keeps_old(self):
        vault, data = self.fake()
        vault.save(json.dumps({'refresh_token': 'old'}))
        before, write = dict(data), vault._write
        def fail(name, value):
            if name == vault.target:
                raise OSError('vault')
            write(name, value)
        vault._write = fail
        with self.assertRaises(OSError):
            vault.save(json.dumps({'refresh_token': 'x' * 9000}))
        self.assertEqual(data, before)

    def test_missing_chunk_fails_closed(self):
        vault, data = self.fake()
        vault.save(json.dumps({'refresh_token': 'x' * 5000}))
        data.pop(next(k for k in data if k != vault.target))
        with self.assertRaises(ValueError):
            vault.load()


@unittest.skipUnless(os.name == 'nt', 'Requires real Windows APIs')
class WindowsTests(TempCase):
    def test_dpapi(self):
        protector = DPAPI()
        value = 'Секретный текст'.encode()
        encrypted = protector.protect(value)
        self.assertNotIn(value, encrypted)
        self.assertEqual(protector.unprotect(encrypted), value)
        with self.assertRaises(OSError):
            protector.unprotect(b'corrupted')

    def test_credential_manager(self):
        import uuid
        vault = WindowsVault('test-' + uuid.uuid4().hex)
        self.addCleanup(vault.delete)
        vault.save(json.dumps({'refresh_token': 'x' * 9000}))
        self.assertEqual(vault.load()['refresh_token'], 'x' * 9000)
        vault.delete()
        self.assertIsNone(vault.load())

    def test_encrypted_restart(self):
        files = EncryptedFiles(self.path / 'native', DPAPI())
        state = State(files)
        state.record(CHANNEL, A, 'inflight')
        self.assertEqual(State(files).get(CHANNEL, A)['status'], 'unknown')
