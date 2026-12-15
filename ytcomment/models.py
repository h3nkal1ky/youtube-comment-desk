"""Validated input formats, paired TXT and portable history."""
import csv
import io
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlencode

VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}\Z')
CHANNEL_ID = re.compile(r'UC[A-Za-z0-9_-]{22}\Z')
COMMENT_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}\Z')
MAX_INPUT, MAX_JOBS = 10 * 1024 * 1024, 10000
RESULT_FIELDS = ['channel_id', 'video_id', 'status', 'comment_id', 'published_at_utc', 'code']


def video_id_from_url(value):
    value = value.strip()
    if VIDEO_ID.fullmatch(value):
        return value
    parsed = urlparse(value)
    if parsed.scheme not in {'https', 'http'} or parsed.username or parsed.password:
        raise ValueError('Нужна ссылка YouTube или ID видео из 11 символов')
    host, parts = (parsed.hostname or '').lower(), [p for p in parsed.path.split('/') if p]
    candidate = ''
    if host in {'youtu.be', 'www.youtu.be'} and len(parts) == 1:
        candidate = parts[0]
    elif host in {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}:
        if parsed.path == '/watch':
            ids = parse_qs(parsed.query).get('v', [])
            candidate = ids[0] if len(ids) == 1 else ''
        elif len(parts) == 2 and parts[0] in {'shorts', 'live', 'embed'}:
            candidate = parts[1]
    if not VIDEO_ID.fullmatch(candidate):
        raise ValueError('Неподдерживаемая ссылка YouTube')
    return candidate


def video_url(video_id):
    return 'https://www.youtube.com/watch?' + urlencode({'v': video_id})


def comment_url(video_id, comment_id):
    return 'https://www.youtube.com/watch?' + urlencode({'v': video_id, 'lc': comment_id})


@dataclass(frozen=True)
class Job:
    video_id: str
    comment: str

    def __post_init__(self):
        if not isinstance(self.video_id, str) or not VIDEO_ID.fullmatch(self.video_id):
            raise ValueError('Некорректный ID видео')
        if not isinstance(self.comment, str) or not self.comment.strip():
            raise ValueError('Пустой комментарий')
        if len(self.comment) > 10000:
            raise ValueError('Комментарий длиннее 10 000 символов')
        if any(ord(c) < 32 and c not in '\r\n\t' for c in self.comment):
            raise ValueError('Недопустимые управляющие символы в комментарии')

    @property
    def url(self):
        return video_url(self.video_id)

    def to_dict(self):
        return asdict(self)


def validate_jobs(jobs):
    if not jobs or len(jobs) > MAX_JOBS:
        raise ValueError(f'План должен содержать от 1 до {MAX_JOBS} строк')
    seen = set()
    for job in jobs:
        if job.video_id in seen:
            raise ValueError(f'Повтор видео {job.video_id}; оставьте одну пару')
        seen.add(job.video_id)
    return jobs


def read_text(path, allow_utf16=False):
    path = Path(path)
    with path.open('rb') as stream:
        raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise ValueError(f'{path.name}: файл больше 10 МБ')
    encoding = 'utf-16' if allow_utf16 and raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        return raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError(f'{path.name}: сохраните файл в UTF-8') from exc


@dataclass(frozen=True)
class TextList:
    path: Path
    rows: tuple
    blank_lines: int


def read_text_list(path):
    path = Path(path)
    lines = read_text(path, True).replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if lines[-1] == '':
        lines.pop()
    rows = tuple((i, text.strip()) for i, text in enumerate(lines, 1) if text.strip())
    if not rows or len(rows) > MAX_JOBS:
        raise ValueError(f'{path.name}: нужно от 1 до {MAX_JOBS} непустых строк')
    return TextList(path, rows, len(lines) - len(rows))


def pair_text_lists(comments, urls):
    if comments.path.resolve() == urls.path.resolve():
        raise ValueError('Выберите два разных файла')
    if len(comments.rows) != len(urls.rows):
        raise ValueError(f'Количество не совпадает: комментариев {len(comments.rows)}, ссылок {len(urls.rows)}. План не изменён.')
    jobs, seen = [], {}
    for (cn, text), (un, url) in zip(comments.rows, urls.rows, strict=True):
        try:
            vid = video_id_from_url(url)
        except ValueError as exc:
            raise ValueError(f'{urls.path.name}, строка {un}: {exc}') from exc
        if vid in seen:
            raise ValueError(f'{urls.path.name}: повтор видео в строках {seen[vid]} и {un}. Удалите повтор вместе с парным комментарием.')
        seen[vid] = un
        try:
            jobs.append(Job(vid, text))
        except ValueError as exc:
            raise ValueError(f'{comments.path.name}, строка {cn}: {exc}') from exc
    return validate_jobs(jobs)


def read_paired_jobs(comments, urls):
    return pair_text_lists(read_text_list(comments), read_text_list(urls))


def read_jobs(path):
    path = Path(path)
    text = read_text(path)
    if path.suffix.lower() == '.json':
        data = json.loads(text)
        rows = data.get('jobs') if isinstance(data, dict) else data
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('Ожидается JSON-список объектов url/comment')
    elif path.suffix.lower() in {'.csv', '.tsv', '.txt'}:
        # Normalize Windows/legacy line endings before CSV parsing. Newlines inside
        # quoted comments are content and must be identical on every platform.
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=',' if path.suffix.lower() == '.csv' else '\t')
        if not reader.fieldnames or not {'url', 'comment'}.issubset(reader.fieldnames):
            raise ValueError('Таблица должна иметь заголовок url,comment. Обычные TXT загрузите через «Два TXT» или --comments-file / --urls-file.')
        rows = list(reader)
    else:
        raise ValueError('Ожидается CSV, TSV или JSON')
    jobs = []
    for number, row in enumerate(rows, 2):
        try:
            if None in row:
                raise ValueError('Лишний столбец; текст с разделителем заключите в кавычки')
            url, text = row.get('url', row.get('video_id', '')), row.get('comment', '')
            if not isinstance(url, str) or not isinstance(text, str):
                raise ValueError('Ссылка и комментарий должны быть строками')
            if not url.strip() and not text.strip():
                continue
            jobs.append(Job(video_id_from_url(url), text.strip()))
        except ValueError as exc:
            raise ValueError(f'Строка {number}: {exc}') from exc
    return validate_jobs(jobs)


def validate_result(row):
    if not isinstance(row, dict):
        raise ValueError('Некорректный результат')
    result = {key: row.get(key, '') for key in RESULT_FIELDS}
    if any(not isinstance(value, str) for value in result.values()):
        raise ValueError('Поля результата должны быть строками')
    if not CHANNEL_ID.fullmatch(result['channel_id']) or not VIDEO_ID.fullmatch(result['video_id']):
        raise ValueError('Некорректный канал или видео в истории')
    if result['status'] not in {'sent', 'unknown', 'failed'}:
        raise ValueError('Статус истории: sent, unknown или failed')
    if result['comment_id'] and not COMMENT_ID.fullmatch(result['comment_id']):
        raise ValueError('Некорректный ID комментария')
    if len(result['code']) > 100 or len(result['published_at_utc']) > 64:
        raise ValueError('Слишком длинное поле истории')
    return result


def read_results(path):
    path = Path(path)
    text = read_text(path)
    if path.suffix.lower() == '.json':
        data = json.loads(text)
        rows = data.get('results') if isinstance(data, dict) else data
    elif path.suffix.lower() == '.csv':
        reader = csv.DictReader(io.StringIO(text, newline=''))
        if not reader.fieldnames or not {'channel_id', 'video_id'}.issubset(reader.fieldnames):
            raise ValueError('Нужны столбцы channel_id,video_id')
        rows = list(reader)
        if 'status' not in reader.fieldnames:
            for row in rows:
                row['status'] = 'sent'
    else:
        raise ValueError('Импорт результатов: CSV или JSON')
    if not isinstance(rows, list):
        raise ValueError('Нужен список результатов')
    return [validate_result(row) for row in rows]


def export_results(path, records):
    path = Path(path)
    rows = [validate_result(r) for r in records]
    if path.suffix.lower() not in {'.json', '.csv', '.txt'}:
        raise ValueError('Экспорт: JSON, CSV, TXT со ссылками')
    with path.open('x', encoding='utf-8-sig' if path.suffix.lower() == '.csv' else 'utf-8', newline='') as stream:
        if path.suffix.lower() == '.json':
            json.dump({'version': 1, 'results': rows}, stream, ensure_ascii=False, indent=2)
        elif path.suffix.lower() == '.txt':
            for row in rows:
                if row['status'] == 'sent' and row['comment_id']:
                    stream.write(comment_url(row['video_id'], row['comment_id']) + '\n')
        else:
            writer = csv.DictWriter(stream, fieldnames=RESULT_FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: ("'" + v if k in {'code', 'published_at_utc'} and v.lstrip().startswith(('=', '+', '-', '@')) else v) for k, v in row.items()})
