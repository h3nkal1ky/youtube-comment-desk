from pathlib import Path


from .api import OAuthCancelled, forget_login, authorize
from .workflow import CommentWorkflow
from .accounts import ProfileFiles

BASE = Path(__file__).resolve().parent.parent

class Accounts:
    def reload_accounts(self):
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for p in self.profiles.profiles:
            self.account_combo.addItem(p['title'] + (' · подключён' if p['channel_id'] else ' · не проверен'))
        self.account_combo.setCurrentIndex(next((i for i, p in enumerate(self.profiles.profiles)
                                                 if p['id'] == self.profiles.active['id']), 0))
        self.account_combo.blockSignals(False)
        # Profile titles are already visible in the selector. Never expose the raw
        # channel ID as a permanent label on the publication screen.

    def switch_profile(self, profile_id):
        if self.busy:
            raise ValueError('Нельзя переключать аккаунт во время проверки или отправки')
        self.profiles.activate(profile_id)
        p = self.profiles.active
        self.flow = CommentWorkflow(ProfileFiles(self.flow.state.files, p['id']), self.flow.state,
                                    profile_id=p['id'], expected_channel_id=p['channel_id'])
        self.credentials_path = Path(p['credentials_path'] or BASE / 'credentials.json')
        if hasattr(self, 'credential_edit'):
            self.credential_edit.setText(str(self.credentials_path))
        self.pair_paths = {'comments': None, 'urls': None}
        self.pair_pending = False
        self._post_targets = ()
        self._post_profile = None
        self._send_previous_ids = {}
        self._post_session = None
        self.postcheck_label.setText('После публикации комментарии будут автоматически проверены по ID.')
        for value in self.pair_labels.values():
            value.setText('Файл не выбран')
        self.history_filter.setCurrentIndex(1)  # show channel history, not an inactive previous plan
        self.reload_accounts()
        self.refresh()
        self.status('Активный профиль: ' + p['title'] + '. План и история переключены.')

    def on_account_selected(self, index):
        profiles = self.profiles.profiles
        if 0 <= index < len(profiles):
            candidate = profiles[index]['id']
            if candidate != self.profiles.active['id']:
                if self.busy:
                    self.reload_accounts()
                    return
                self.guard(lambda: self.switch_profile(candidate))

    def add_account(self):
        self.require_live()
        if not self.credentials_path.is_file():
            raise ValueError('Сначала укажите OAuth Desktop credentials.json в настройках')
        # Each additional OAuth profile uses an independent Credential Manager key.
        new_id = self.profiles.new_id()
        credentials_path = Path(self.credentials_path)
        def work(stop, emit):
            if stop.is_set():
                raise ValueError('Отменено')
            try:
                api = authorize(credentials_path, profile_id=new_id, cancel_event=stop)
                if stop.is_set():
                    raise OAuthCancelled('Вход в Google отменён')
                channel = api.channel()
                if stop.is_set():
                    raise OAuthCancelled('Вход в Google отменён')
                api.persist_credentials()
                return new_id, channel.id, channel.title, str(credentials_path)
            except OAuthCancelled:
                # An incomplete account must not leave an orphaned OAuth token.
                try:
                    forget_login(credentials_path, profile_id=new_id)
                except Exception:
                    pass
                raise
        self.start_task('Google OAuth: выберите дополнительный канал в браузере…',
                        work, self.account_added, oauth=True)

    def account_added(self, result):
        profile_id, channel_id, title, credentials_path = result
        try:
            self.profiles.register(profile_id, channel_id, title, credentials_path)
        except (ValueError, OSError) as exc:
            # Do not keep a second token for a channel already registered.
            try:
                forget_login(Path(credentials_path), profile_id=profile_id)
            except Exception:
                pass
            self.notice('Не удалось добавить канал', str(exc), error=True)
            return
        # Signal 'succeeded' arrives before 'finished': busy is still True.
        self._pending_profile_switch = profile_id
        self.notice('Канал подключён', title + '. История и план разделены по профилям.')

    def remove_active_account(self):
        self.require_live()
        p = self.profiles.active
        if p['id'] == 'legacy':
            raise ValueError('Основной аккаунт нельзя удалить; используйте «Выйти из Google»')
        if not self.confirm('Отключить профиль?',
                            'OAuth-токен будет удалён. История останется в защищённом хранилище, план — на диске.',
                            'Отключить'):
            return
        forget_login(Path(p['credentials_path']), profile_id=p['id'])
        self.profiles.remove(p['id'])
        self.switch_profile('legacy')

