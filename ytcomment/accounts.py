"""Encrypted account metadata and account-scoped plans. No Qt or network code.

Legacy profile intentionally reuses 2.5.x's plan.dpapi and Credential Manager
entry. New profiles receive distinct plans and OAuth vault names. The global
State already keys each comment by (YouTube channel ID, video ID).
"""
import re
import uuid
from .models import Job, CHANNEL_ID, validate_jobs

PROFILE_ID = re.compile(r'(?:legacy|[0-9a-f]{32})\Z')


class ProfileStore:
    def __init__(self, files):
        self.files = files
        data = files.read('profiles.dpapi', None)
        if data is None:
            data = {'version': 1, 'active': 'legacy', 'profiles': [
                {'id': 'legacy', 'title': 'Основной аккаунт', 'channel_id': '', 'credentials_path': ''}
            ]}
        self._validate(data)
        self.data = data

    @staticmethod
    def _validate(data):
        try:
            if data['version'] != 1 or not isinstance(data['profiles'], list) or not data['profiles']:
                raise ValueError()
            ids, channels = set(), set()
            for p in data['profiles']:
                if not PROFILE_ID.fullmatch(p['id']) or p['id'] in ids:
                    raise ValueError()
                if not isinstance(p['title'], str) or not 1 <= len(p['title']) <= 160:
                    raise ValueError()
                if not isinstance(p['credentials_path'], str) or len(p['credentials_path']) > 2048:
                    raise ValueError()
                channel = p['channel_id']
                if channel and (not CHANNEL_ID.fullmatch(channel) or channel in channels):
                    raise ValueError()
                ids.add(p['id'])
                if channel:
                    channels.add(channel)
            if data['active'] not in ids:
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            raise ValueError('Повреждён список аккаунтов profiles.dpapi; данные не сброшены автоматически') from None

    def _save(self):
        self._validate(self.data)
        self.files.write('profiles.dpapi', self.data)

    @property
    def profiles(self):
        return list(self.data['profiles'])

    @property
    def active(self):
        return self.get(self.data['active'])

    def get(self, profile_id):
        return next((p for p in self.data['profiles'] if p['id'] == profile_id), None)

    def activate(self, profile_id):
        if not self.get(profile_id):
            raise ValueError('Неизвестный профиль')
        self.data['active'] = profile_id
        self._save()

    def new_id(self):
        return uuid.uuid4().hex

    def register(self, profile_id, channel_id, title, credentials_path):
        if not PROFILE_ID.fullmatch(profile_id) or profile_id == 'legacy' or self.get(profile_id):
            raise ValueError('Некорректный или повторный ID профиля')
        if not CHANNEL_ID.fullmatch(channel_id) or any(p['channel_id'] == channel_id for p in self.profiles):
            raise ValueError('Этот YouTube-канал уже подключён')
        self.data['profiles'].append({'id': profile_id, 'channel_id': channel_id,
                                      'title': title, 'credentials_path': str(credentials_path)})
        self.data['active'] = profile_id
        self._save()

    def update_channel(self, profile_id, channel_id, title):
        p = self.get(profile_id)
        if not p or not CHANNEL_ID.fullmatch(channel_id):
            raise ValueError('Неизвестный профиль или ID канала')
        if p['channel_id'] and p['channel_id'] != channel_id:
            raise ValueError('Google вернул другой YouTube-канал. Вход заблокирован; повторите авторизацию.')
        if any(other['id'] != profile_id and other['channel_id'] == channel_id for other in self.profiles):
            raise ValueError('Этот канал уже зарегистрирован в другом профиле')
        p['channel_id'], p['title'] = channel_id, title
        self._save()

    def set_credentials_path(self, profile_id, path):
        p = self.get(profile_id)
        if not p:
            raise ValueError('Неизвестный профиль')
        p['credentials_path'] = str(path)
        self._save()

    def remove(self, profile_id):
        if profile_id == 'legacy':
            raise ValueError('Основной профиль сохранён для совместимости со старой версией')
        if not self.get(profile_id):
            raise ValueError('Профиль отсутствует')
        self.data['profiles'] = [p for p in self.profiles if p['id'] != profile_id]
        if self.data['active'] == profile_id:
            self.data['active'] = 'legacy'
        self._save()


class ProfileFiles:
    """Plan namespace adapter; State history and quota still use the common files."""
    def __init__(self, files, profile_id):
        if not PROFILE_ID.fullmatch(profile_id):
            raise ValueError('Некорректный ID профиля')
        self.files, self.profile_id = files, profile_id
        self.directory = files.directory

    @property
    def plan_name(self):
        return 'plan.dpapi' if self.profile_id == 'legacy' else f'plan.{self.profile_id}.dpapi'

    def read(self, name, default=None):
        return self.files.read(name, default)

    def write(self, name, value):
        return self.files.write(name, value)

    def load_plan(self):
        data = self.files.read(self.plan_name, None)
        if data is None:
            return []
        try:
            if data['version'] != 1 or not isinstance(data['jobs'], list):
                raise ValueError()
            jobs = [Job(**row) for row in data['jobs']]
            return validate_jobs(jobs) if jobs else []
        except (KeyError, TypeError, ValueError):
            raise ValueError(f'Повреждён {self.plan_name}') from None

    def save_plan(self, jobs):
        self.files.write(self.plan_name, {'version': 1, 'jobs': [j.to_dict() for j in jobs]})
