"""Desktop interface. Presentation only; business operations live in workflow.py.

PySide6 + PySide6-Fluent-Widgets, with API operations on QThreadPool workers.
"""
import os
import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QMessageBox,
)
from qfluentwidgets import (
    FluentWindow, FluentIcon as FIF, Theme, setTheme, PrimaryPushButton,
    PushButton, InfoBar, InfoBarPosition,
)

from . import __version__
from .api import ApiError, forget_login
from .engine import Engine, STATUS_LABELS, history_status, reason_text
from .models import (
    read_text_list, pair_text_lists, read_jobs, read_results, export_results,
    video_id_from_url, video_url,
)
from .qt_workers import Task
from .session import SessionFiles
from .storage import InstanceLock, State, default_data_dir
from .workflow import CommentWorkflow
from .accounts import ProfileStore, ProfileFiles
from .confirmation import PostPublicationSchedule, quota_reset_countdown, format_countdown

BASE = Path(__file__).resolve().parent.parent
from .ui_components import (
    MUTED, BLUE, GREEN, AMBER, RED, STYLES,
    table_item,
)

from .ui_planpage import PlanPage
from .ui_accounts import Accounts
from .ui_resultspage import ResultsPage
from .ui_settingspage import SettingsPage
from .ui_resultactions import ResultActions

class DeskWindow(PlanPage, Accounts, ResultsPage, SettingsPage, ResultActions, FluentWindow):
    def __init__(self, flow, demo=False, profiles=None):
        super().__init__()
        self.flow, self.demo = flow, demo
        self.profiles = profiles or ProfileStore(flow.state.files)
        if self.profiles.active['id'] != self.flow.profile_id:
            p = self.profiles.active
            self.flow = CommentWorkflow(ProfileFiles(flow.state.files, p['id']), flow.state,
                                        profile_id=p['id'], expected_channel_id=p['channel_id'])
        self.busy = False
        self.oauth_active = False
        self.closing_requested = False
        self.worker = None
        self.stop = threading.Event()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.pair_paths = {'comments': None, 'urls': None}
        self.pair_pending = False
        self.credentials_path = Path(self.profiles.active['credentials_path'] or BASE / 'credentials.json')
        self.last_status = 'Готово к работе'
        self.last_monitor = 'Автопроверка ещё не запускалась'
        self._post_targets = ()
        self._post_profile = None
        self._send_previous_ids = {}
        self._post_session = None
        self._postcheck_active = False
        self._post_session = None
        self._publishing_active = False
        self.next_monitor = time.monotonic() + 120
        self.action_controls = []
        self.setWindowTitle('YouTube Comment Desk · ' + __version__ + '   |   План и результаты доступны до выхода')
        self.resize(1490, 930)
        self.setMinimumSize(1130, 730)
        icon = BASE / 'assets' / 'app.ico'
        if icon.is_file():
            self.setWindowIcon(QIcon(str(icon)))
        self._build_plan()
        self._build_history()
        self._build_settings()
        self.addSubInterface(self.plan_page, FIF.HOME, 'Публикации')
        self.addSubInterface(self.history_page, FIF.HISTORY, 'Сеанс')
        self.addSubInterface(self.settings_page, FIF.SETTING, 'Настройки')
        if not self.demo:
            self.bind_preferences()
        self.setStyleSheet(self.styleSheet() + '\n' + STYLES)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.monitor_tick)
        self.timer.start(15000)
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.periodic_tick)
        self.clock_timer.start(1000)
        self.refresh()
        self.update_quota_clock()

    def action_button(self, text, callback, primary=False, parent=None):
        button = PrimaryPushButton(text, parent) if primary else PushButton(text, parent)
        button.clicked.connect(lambda: self.guard(callback))
        self.action_controls.append(button)
        return button

    def status(self, message):
        self.last_status = message
        for bar in (self.plan_footer, self.history_footer):
            bar.setText(message)

    def notice(self, title, detail='', error=False):
        if error:
            QMessageBox.warning(self, title, detail or title)
        else:
            # Native Fluent notification, no modal interruption for information.
            InfoBar.info(title=title, content=detail, orient=Qt.Orientation.Horizontal,
                         isClosable=True, position=InfoBarPosition.TOP_RIGHT,
                         duration=4500, parent=self)

    def confirm(self, title, text, action='Подтвердить'):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(title)
        dialog.setText(title)
        dialog.setInformativeText(text)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.button(QMessageBox.StandardButton.Yes).setText(action)
        dialog.button(QMessageBox.StandardButton.Cancel).setText('Отмена')
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def guard(self, action):
        if self.busy:
            return
        try:
            return action()
        except (ValueError, OSError, ApiError) as exc:
            self.notice('Операция остановлена', str(exc), error=True)
        except Exception as exc:
            self.notice('Не удалось выполнить операцию', f'{type(exc).__name__}: {exc}', error=True)

    def toggle_section(self, body, button, title):
        body.setVisible(not body.isVisible())
        button.setText(title + ('  ▾' if body.isVisible() else '  ▸'))

    def selected_plan_id(self):
        selected = self.plan_table.selectionModel().selectedRows()
        return self.plan_table.item(selected[0].row(), 1).text() if selected else None

    def on_plan_selection(self):
        # The batch is immutable after import; editing is deliberately not
        # exposed on the main screen. The workflow's data methods remain.
        return

    def open_selected_video(self):
        vid = self.selected_plan_id()
        if vid:
            webbrowser.open(video_url(vid))

    def block_selected_video(self):
        vid = self.selected_plan_id()
        if vid:
            self.flow.state.blacklist(vid, channel_id=self.flow.channel_id, profile_id=self.flow.profile_id)
            self.flow.invalidate()
            self.refresh()

    def choose_txt(self, kind):
        selected, _ = QFileDialog.getOpenFileName(self, 'Выбор TXT', '', 'Текстовые файлы (*.txt);;Все файлы (*)')
        if not selected:
            return
        data = read_text_list(Path(selected))
        # Starting a new file selection immediately cancels permission for
        # any previous batch; only the successful pair import can re-enable it.
        self.flow.deactivate_plan()
        self.pair_paths[kind] = Path(selected)
        self.pair_pending = True
        self._post_targets = ()
        self._send_previous_ids = {}
        self._post_profile = None
        self._post_session = None
        self.postcheck_label.setText('После публикации комментарии будут автоматически проверены по ID.')
        self.pair_labels[kind].setText(f'{data.path.name}\nНепустых строк: {len(data.rows)} · пропущено пустых: {data.blank_lines}')
        self.import_feedback.setText('Ожидание второго файла…' if not all(self.pair_paths.values()) else 'Оба файла выбраны, собираю пакет…')
        self.refresh()
        if all(self.pair_paths.values()):
            self.import_pairs()

    def clear_pair_selection(self, deactivate=True):
        self.pair_paths = {'comments': None, 'urls': None}
        self.pair_pending = False
        self._post_targets = ()
        self._send_previous_ids = {}
        self._post_profile = None
        self._post_session = None
        self.postcheck_label.setText('После публикации комментарии будут автоматически проверены по ID.')
        if deactivate:
            self.flow.deactivate_plan()
        for lab in self.pair_labels.values():
            lab.setText('Файл не выбран')
        self.import_feedback.setText('Выбор сброшен. Сохранённый пакет неактивен.')
        self.refresh()

    def restore_previous_plan(self):
        if self.pair_pending:
            raise ValueError('Завершите выбор двух TXT-файлов либо сбросьте выбор')
        if self.flow.plan_activated:
            raise ValueError('Текущий пакет уже активен')
        if not self.flow.jobs:
            raise ValueError('Сохранённого пакета нет')
        count = len(self.flow.jobs)
        account = self.profiles.active['title']
        if not self.confirm('Восстановить предыдущий пакет?',
                f'Профиль: {account}\nСохранённых пар: {count}\n\n'
                'Пакет будет активирован и проверен заново. Среди него могут быть '
                'комментарии, подходящие к повторной публикации. '
                'Сама активация ничего не отправляет; для отправки потребуется отдельное подтверждение.',
                'Восстановить и проверить'):
            return
        self.flow.restore_saved_plan()
        self.import_feedback.setText(f'Восстановлен сохранённый пакет: {count} пар. Выполняется проверка.')
        self.history_filter.setCurrentIndex(0)
        self.refresh()
        if not self.demo:
            self.check_plan()

    def replace_plan(self, jobs):
        if self.flow.plan_activated and self.flow.jobs and not self.confirm('Заменить план?',
                  f'Будет загружено {len(jobs)} пар. Предыдущая история публикаций останется.', 'Заменить'):
            return False
        self.flow.replace_plan(jobs)
        self._post_targets = ()
        self._send_previous_ids = {}
        self._post_profile = None
        self._post_session = None
        self.postcheck_label.setText('После публикации комментарии будут автоматически проверены по ID.')
        self.pair_pending = False
        self.history_filter.setCurrentIndex(0)
        self.refresh()
        self.switchTo(self.plan_page)
        return True

    def import_pairs(self):
        if not all(self.pair_paths.values()):
            raise ValueError('Выберите оба TXT-файла')
        comments = read_text_list(self.pair_paths['comments'])
        urls = read_text_list(self.pair_paths['urls'])
        jobs = pair_text_lists(comments, urls)
        if self.replace_plan(jobs):
            self.import_feedback.setText(f'Проверено пар: {len(jobs)}')
            self.status(f'Загружено {len(jobs)} пар; проверка запускается автоматически.')
            self.pair_paths = {'comments': None, 'urls': None}
            if not self.demo and self.credentials_path.is_file():
                QTimer.singleShot(0, lambda: self.guard(self.check_plan))
        else:
            self.clear_pair_selection()

    def import_structured(self):
        selected, _ = QFileDialog.getOpenFileName(self, 'Импорт плана', '', 'Таблица (*.csv *.tsv *.json *.txt)')
        if selected and self.replace_plan(read_jobs(Path(selected))):
            self.clear_pair_selection(deactivate=False)
            self.import_feedback.setText('Структурированный файл импортирован и активирован в этом сеансе.')
            if not self.demo and self.credentials_path.is_file():
                QTimer.singleShot(0, lambda: self.guard(self.check_plan))

    def require_live(self):
        if self.demo:
            raise ValueError('Демонстрационный режим: Google API и текущий сеанс недоступны')
        if not self.credentials_path.is_file() and not (self.flow.engine and self.flow.engine.api):
            raise ValueError('Укажи файл credentials.json на странице настроек')

    def settings(self):
        limit, delay = self.budget_spin.value(), self.delay_spin.value()
        Engine(self.flow.state, None, limit, delay)
        return limit, delay

    def start_task(self, title, work, done, *, oauth=False):
        if self.busy:
            return
        self.busy = True
        self.oauth_active = oauth
        self.stop = threading.Event()
        self.status(title)
        self.refresh_controls()
        task = Task(lambda emit: work(self.stop, emit))
        self.worker = task
        task.signals.progress.connect(self.on_progress)
        task.signals.succeeded.connect(done)
        task.signals.failed.connect(self.on_task_error)
        task.signals.finished.connect(self.on_task_finished)
        self.pool.start(task)

    def on_task_error(self, message):
        if self._postcheck_active:
            if self._post_session:
                self._post_session.fail_round()
                self.show_postcheck_summary()
            self._postcheck_active = False
        if self._publishing_active:
            self._publishing_active = False
            self._schedule_postcheck('Отправка остановлена; проверяю сохранённые новые ID…')
        if message.startswith('OAuthCancelled:'):
            self.status('Вход в Google отменён. Можно продолжать работу.')
            if not self.closing_requested:
                self.notice('Вход отменён', 'Новый канал не добавлен.')
            return
        self.status('Операция остановлена: ' + message)
        if not self.closing_requested:
            self.notice('Ошибка операции', message, error=True)

    def on_task_finished(self):
        self.busy = False
        self.oauth_active = False
        self.worker = None
        pending = getattr(self, '_pending_profile_switch', None)
        if pending:
            self._pending_profile_switch = None
            self.guard(lambda: self.switch_profile(pending))
        self.refresh()
        if self.closing_requested:
            QTimer.singleShot(0, self.close)

    def on_progress(self, vid, status, code):
        if (self._postcheck_active and self._post_session and
                vid in self._post_session.targets and status in {'unknown', 'unchecked'}):
            # A read-only API miss after INSERT does not undo the write.
            self.flow.statuses[vid] = ('sent', 'postcheckPending')
            self.status(f'{vid}: отправлен, ожидает подтверждения через API')
        else:
            self.flow.statuses[vid] = (status, code)
            self.status(f'{vid}: {STATUS_LABELS.get(status, status)} · {reason_text(code)}')
        self.refresh_plan()

    def request_stop(self):
        if not self.busy:
            return
        self.stop.set()
        self.stop_btn.setEnabled(False)
        self.cancel_oauth_btn.setEnabled(False)
        self.status('Отмена Google OAuth…' if self.oauth_active else 'Остановка после текущего запроса…')

    def check_plan(self):
        self.require_live()
        self.flow.require_activated_plan()
        if self.pair_pending:
            raise ValueError('Сначала собери пары из выбранных TXT')
        if not self.flow.jobs:
            raise ValueError('Сначала загрузите или добавьте пары')
        limit, delay = self.settings()
        self.flow.invalidate()
        self.start_task('Подключение к YouTube и проверка текущего плана…',
                        lambda stop, emit: self.flow.inspect_plan(self.credentials_path, limit, delay, stop, emit),
                        self.plan_done)

    def plan_done(self, batch):
        try:
            self.profiles.update_channel(self.profiles.active['id'], batch.channel.id, batch.channel.title)
        except ValueError as exc:
            self.flow.invalidate(disconnect=True)
            self.notice('Неверный аккаунт', str(exc), error=True)
            return
        self.flow.expected_channel_id = batch.channel.id
        self.reload_accounts()
        new, restore = self.flow.approved_send_counts()
        self.status(f'Проверено: {len(batch.items)}. Новых: {new}, возможных восстановлений: {restore}. Подтвердите один общий пакет.')
        self.schedule_monitor()

    def send(self):
        self.require_live()
        self.flow.require_activated_plan()
        if self.pair_pending or not self.flow.batch:
            raise ValueError('Сначала дождитесь проверки пакета')
        new, restore = self.flow.approved_send_counts()
        if not (new or restore):
            raise ValueError('Нет подходящих комментариев')
        if not self.confirm(f'Подтвердить пакет: до {new + restore} комментариев?',
                f'YouTube-канал: {self.flow.batch.channel.title}\n'
                f'Новых публикаций: {new}\nВозможных восстановлений: {restore}\n\n'
                'Для восстановления перед отправкой старый ID перепроверяется дважды. '
                'Найденные и неопределённые записи будут пропущены. '
                'На каждое видео допускается не более одной повторной отправки за этот пакет. '
                'Для следующего восстановления нужен новый сохранённый ID, повторная проверка и новое подтверждение.', 'Опубликовать'):
            return
        # Snapshot only the candidate IDs before a network write. The later
        # verification targets only entries that really received NEW saved IDs.
        candidates = {item.job.video_id for item in self.flow.batch.ready}
        candidates.update(row['video_id'] for row in self.flow.recovery_preview())
        channel = self.flow.channel_id
        self._send_previous_ids = {
            vid: (row.get('comment_id') if (row := self.flow.state.get(channel, vid)) else None)
            for vid in candidates
        }
        self._post_profile = self.flow.profile_id
        self.postcheck_label.setText('Идёт отправка; проверка новых ID начнётся автоматически.')
        self._publishing_active = True
        self.start_task(f'Пакет: {new} новых, до {restore} восстановлений…',
                        lambda stop, emit: self.flow.publish_approved(stop, emit), self.send_done)

    def send_done(self, result):
        self._publishing_active = False
        self.status(f"Обработка завершена: новых попыток {result['new_attempted']}, "
                    f"восстановлений {result['recovered_attempted']}, пропущено {result['held']}.")
        self.schedule_monitor(minutes=1)
        self._schedule_postcheck('Публикация завершена; проверяю сохранённые новые ID…')

    def _schedule_postcheck(self, reason):
        channel = self.flow.channel_id
        # Freeze the actual NEW IDs returned by successful INSERT in this send.
        target_ids = {
            vid: row['comment_id']
            for vid, previous in self._send_previous_ids.items()
            if (row := self.flow.state.get(channel, vid))
            and row['status'] == 'sent' and row.get('comment_id')
            and row['comment_id'] != previous
        }
        self._post_targets = tuple(target_ids)
        self._post_session = (PostPublicationSchedule(target_ids) if target_ids else None)
        if self._post_session:
            self.show_postcheck_summary(reason)
        else:
            self.postcheck_label.setText(
                'Новых сохранённых ID нет: проверка после отправки не требуется. '
                'Неизвестные результаты отправки не публикуются повторно.')

    def update_quota_clock(self):
        seconds = quota_reset_countdown()
        self.quota_reset_label.setText('Сброс через ' + format_countdown(seconds) + ' (PT)')
        # The existing quota ledger already uses the Pacific day boundary.
        # Reading it here refreshes the displayed local estimate at midnight,
        # even if the user leaves the app open with no new API requests.
        if self.flow.engine:
            try:
                value = self.flow.state.remaining(self.flow.engine.api.project,
                                                  self.flow.engine.limit)
                self.metrics['quota'].setText(str(value))
            except Exception:
                pass

    def periodic_tick(self):
        self.update_quota_clock()
        if (not self.busy and not self.demo and not self.closing_requested
                and self._post_session and not self._post_session.finished
                and self._post_session.due()):
            self.guard(self.start_postcheck)

    def show_postcheck_summary(self, prefix=''):
        session = self._post_session
        if not session:
            return
        numbers = session.counts
        if session.finished:
            pending_line = (f"Не подтверждено: {numbers['unconfirmed']} · "
                            f"ошибки проверки: {numbers['errors']}.")
            if numbers['unconfirmed'] or numbers['errors']:
                pending_line += ' Отправка сохранена; проверка API не доказала удаления.'
            else:
                pending_line = 'Все отправленные комментарии подтверждены API.'
        else:
            seconds = session.seconds_until_next()
            pending_line = (f"Ожидают подтверждения: {numbers['pending']}. "
                            + (f'Следующая проверка через {max(0, int(seconds + .999))} с.'
                               if seconds is not None else 'Проверка выполняется.'))
        self.postcheck_label.setText(
            (prefix + ' ' if prefix else '') +
            f"Отправлено: {numbers['sent']} · подтверждено через API: {numbers['confirmed']}. "
            + pending_line + ' Повторная публикация не выполняется.')

    def start_postcheck(self):
        session = self._post_session
        if (self.busy or self.demo or self.closing_requested or not session or
                session.finished or not session.due() or
                self.flow.profile_id != self._post_profile):
            return
        target_ids = session.begin_round()
        limit, delay = self.settings()
        self._postcheck_active = True
        self.show_postcheck_summary(f'Проверка {session.stage}/4.')
        self.start_task('Автоматическая проверка отправленных ID, без повторной публикации…',
                        lambda stop, emit: self.flow.verify_published(
                            tuple(target_ids), self.credentials_path, limit, delay, stop, emit,
                            defer_missing=True, expected_ids=target_ids),
                        self.postcheck_done)

    def postcheck_done(self, summary):
        self._postcheck_active = False
        session = self._post_session
        if not session:
            return
        session.complete_round(summary.get('outcomes', {}))
        self.show_postcheck_summary()
        self.status('Автоматический контроль: ' + self.postcheck_label.text())
        self.schedule_monitor()

    def check_history(self, automatic=False):
        self.require_live()
        limit, delay = self.settings()
        self.flow.invalidate()
        self.last_monitor = 'Проверка сохранённых ID выполняется…'
        self.start_task('Проверка комментариев по сохранённым ID…',
                        lambda stop, emit: self.flow.verify_history(self.credentials_path, limit, delay, stop, emit),
                        self.history_done)

    def history_done(self, summary):
        self.last_monitor = (f"Последняя проверка: {time.strftime('%H:%M:%S')} · "
                             f"найдено {summary['found']}, не найдено {summary['unconfirmed']}, ошибок {summary['error']}")
        self.status(self.last_monitor + '. Неподтверждённое отсутствие не доказывает удаления.')
        self.schedule_monitor()

    def schedule_monitor(self, minutes=None):
        try:
            interval = float(self.monitor_choice.currentText()) if minutes is None else float(minutes)
        except (ValueError, AttributeError):
            interval = 60.0
        self.next_monitor = time.monotonic() + max(1, interval) * 60

    def monitor_tick(self):
        if (not self.busy and not self.demo and not self.pair_pending and
                not (self._post_session and not self._post_session.finished) and
                self.monitor_toggle.isChecked() and
                not (self.flow.batch and self.flow.batch.ready) and
                time.monotonic() >= self.next_monitor):
            self.schedule_monitor()
            if any(r['channel_id'] == self.flow.channel_id and r['status'] in {'sent', 'unknown'}
                   and r.get('comment_id') for r in self.flow.state.records.values()):
                self.guard(lambda: self.check_history(automatic=True))

    def choose_credentials(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Google OAuth Desktop', '', 'JSON (*.json)')
        if name:
            self.credentials_path = Path(name)
            self.profiles.set_credentials_path(self.profiles.active['id'], name)
            self.credential_edit.setText(name)
            self.flow.invalidate(disconnect=True)
            self.refresh()

    def logout(self):
        self.require_live()
        if self.confirm('Удалить локальный вход?',
                        'План и история сохранятся. Отзыв доступа в Google выполняется отдельно.', 'Выйти'):
            forget_login(self.credentials_path, profile_id=self.profiles.active['id'])
            self.flow.invalidate(disconnect=True)
            self.notice('Вход в Google удалён', 'План и история сохранены. Для следующей проверки потребуется авторизация.')
            self.refresh()

    def import_history(self):
        self.require_live()
        name, _ = QFileDialog.getOpenFileName(self, 'Импорт истории', '', 'JSON / CSV (*.json *.csv)')
        if name:
            if not self.flow.channel_id:
                raise ValueError('Сначала проверьте и подтвердите активный YouTube-канал')
            records = read_results(Path(name))
            if any(r['channel_id'] != self.flow.channel_id for r in records):
                raise ValueError('Файл содержит историю другого YouTube-канала. Импорт отменён.')
            if self.confirm('Импортировать историю?', f'Количество строк: {len(records)}. Подтвердить объединение?', 'Импорт'):
                self.flow.state.import_results(records)
                self.flow.invalidate()
                self.refresh()

    def export_history(self):
        self.require_live()
        name, _ = QFileDialog.getSaveFileName(self, 'Экспорт истории без шифрования', 'history.json',
                                              'JSON (*.json);;CSV (*.csv);;TXT (*.txt)')
        if name:
            if not self.flow.channel_id:
                raise ValueError('Сначала проверьте активный канал')
            export_results(Path(name), [r for r in self.flow.state.records.values()
                                        if r['channel_id'] == self.flow.channel_id])
            self.notice('История текущего канала экспортирована', 'Файл не зашифрован.')

    def change_block(self, remove):
        self.require_live()
        raw = self.blacklist_edit.text().strip()
        if not raw:
            raise ValueError('Введи ID или ссылку на видео')
        value = raw if raw.startswith('UC') and len(raw) == 24 else video_id_from_url(raw)
        self.flow.state.blacklist(value, remove, channel_id=self.flow.channel_id, profile_id=self.flow.profile_id)
        self.flow.invalidate()
        self.blacklist_edit.clear()
        self.refresh()

    def refresh_controls(self):
        active = not self.busy
        self.cancel_oauth_btn.setVisible(self.busy and self.oauth_active)
        self.cancel_oauth_btn.setEnabled(self.busy and self.oauth_active and not self.stop.is_set())
        for b in self.action_controls:
            b.setEnabled(active)
        post_pending = bool(self._post_session and not self._post_session.finished)
        self.check_btn.setEnabled(active and self.flow.plan_activated and bool(self.flow.jobs) and not self.pair_pending and not post_pending)
        self.verify_btn.setEnabled(active and not post_pending)
        new, recovery = self.flow.approved_send_counts()
        self.send_btn.setEnabled(active and self.flow.plan_activated and bool(new or recovery) and not self.pair_pending and not self.demo)
        has_verified_links = bool(self.verified_links())
        self.copy_all_links_btn.setEnabled(active and has_verified_links)
        self.download_links_btn.setEnabled(active and has_verified_links)
        self.stop_btn.setEnabled(self.busy and not self.stop.is_set())
        for control in (self.delay_spin, self.budget_spin, self.account_combo,
                        self.history_filter, self.monitor_choice):
            control.setEnabled(active)

    def refresh(self):
        self.refresh_plan()
        self.refresh_history()
        self.links_count_label.setText(
            f'Подтверждённых ссылок текущего канала: {len(self.verified_links())}')
        values = self.flow.plan_metrics()
        values['recover'] = len(self.flow.recovery_preview())
        for key in ('total', 'ready', 'sent', 'recover'):
            self.metrics[key].setText(str(values[key]))
        if self.flow.engine:
            try:
                quota = self.flow.state.remaining(self.flow.engine.api.project, self.flow.engine.limit)
                self.metrics['quota'].setText(str(quota))
            except Exception:
                self.metrics['quota'].setText('—')
        else:
            self.metrics['quota'].setText('—')
        blocklists = self.flow.state.blacklist_for(self.flow.channel_id, self.flow.profile_id) if self.flow.channel_id or self.flow.profile_id == 'legacy' else {'videos': [], 'channels': []}
        self.blacklist_info.setText('Видео: ' + (', '.join(blocklists['videos']) or 'нет') +
                                    '\nКаналы: ' + (', '.join(blocklists['channels']) or 'нет'))
        self.monitor_status.setText(self.last_monitor)
        if not self.flow.plan_activated:
            saved = len(self.flow.jobs)
            self.saved_plan_notice.setText(
                f'Предыдущий пакет ({saved} пар) неактивен. '
                'Для новой публикации загрузите оба TXT-файла.' if saved else
                'Активного пакета нет. Загрузите комментарии и ссылки в двух TXT-файлах.')
        else:
            self.saved_plan_notice.setText(
                ('Активен пакет, восстановленный вручную. ' if self.flow.plan_origin == 'restored' else
                 'Активен пакет, загруженный в этом сеансе. ') +
                'Публикация возможна только после проверки и подтверждения.')
        self.refresh_controls()

    def refresh_plan(self):
        table = self.plan_table
        selected = self.selected_plan_id()
        table.blockSignals(True)
        visible_jobs = self.flow.jobs if self.flow.plan_activated else []
        table.setRowCount(len(visible_jobs))
        recovery_ids = {r['video_id'] for r in self.flow.recovery_preview()}
        for i, job in enumerate(visible_jobs):
            status, code = self.flow.statuses.get(job.video_id, ('pending', ''))
            if not self.busy and self.flow.channel_id and job.video_id not in self.flow.statuses:
                previous = self.flow.state.get(self.flow.channel_id, job.video_id)
                if previous and previous['status'] in {'sent', 'unknown', 'inflight'}:
                    status, code = history_status(previous), previous.get('code', '')
            recover = job.video_id in recovery_ids and status == 'unknown'
            tone = (GREEN if status in {'existing', 'sent'} else BLUE if status == 'ready'
                    else RED if status in {'failed', 'unavailable'} else AMBER if status in {'unknown', 'unchecked', 'recovery_hold'}
                    else MUTED)
            display_status = 'Возможное восстановление' if recover else STATUS_LABELS.get(status, status)
            details = ('Старый ID дважды не найден; перед повтором будет новая проверка'
                       if recover else reason_text(code))
            session = self._post_session
            if (session and job.video_id in session.targets and
                    (stored := self.flow.state.get(self.flow.channel_id, job.video_id))
                    and stored['status'] == 'sent'
                    and stored.get('comment_id') == session.targets[job.video_id]):
                if job.video_id in session.confirmed:
                    display_status, tone = 'Подтверждён через API', GREEN
                    details = 'YouTube вернул новый сохранённый ID комментария'
                elif session.finished:
                    display_status, tone = 'Отправлен · API не подтвердил', AMBER
                    details = ('Проверки по ID завершены без подтверждения; публикация повторно не выполнялась')
                else:
                    display_status, tone = 'Отправлен · идёт проверка', BLUE
                    details = 'Ожидаются отложенные проверки ID без повторной отправки'
            for j, value in enumerate((i+1, job.video_id, job.comment.replace('\n', ' '),
                                       display_status, details)):
                table.setItem(i, j, table_item(value, tone if j == 3 else None))
            if selected == job.video_id:
                table.selectRow(i)
        table.blockSignals(False)

    def refresh_history(self):
        table = self.history_table
        mode = self.history_filter.currentIndex()
        plan_ids = {j.video_id for j in self.flow.jobs} if self.flow.plan_activated else set()
        channel = self.flow.channel_id
        rows = [r for r in self.flow.state.records.values()
                if channel and r['channel_id'] == channel]
        totals = {'found': 0, 'missing': 0, 'errors': 0, 'active': len(rows)}
        filtered = []
        for row in rows:
            check = row.get('last_check_status', '')
            if check in totals:
                totals[check] += 1
            if check == 'error':
                totals['errors'] += 1
            if ((mode == 0 and row['video_id'] in plan_ids)
                or mode == 1
                or (mode == 2 and (check in {'missing', 'error'} or row['status'] == 'unknown'))):
                filtered.append(row)
        table.blockSignals(True)
        table.setRowCount(len(filtered))
        plan_text = {j.video_id: j.comment.replace('\n', ' ') for j in self.flow.jobs} if self.flow.plan_activated else {}
        for i, row in enumerate(filtered):
            check = row.get('last_check_status', '')
            status = ('Найден на YouTube' if check == 'found'
                      else 'Не найден через API' if check == 'missing'
                      else 'Ошибка API' if check == 'error'
                      else 'Отправлен · не проверен' if row['status'] == 'sent'
                      else 'Нужна сверка')
            tone = GREEN if check == 'found' else AMBER if check == 'missing' else RED if check == 'error' else MUTED
            session = self._post_session
            if (session and row['video_id'] in session.targets and check != 'found'
                    and row.get('comment_id') == session.targets[row['video_id']]
                    and row['status'] == 'sent'):
                status = ('Отправлен · API не подтвердил' if session.finished else
                          'Отправлен · ожидает проверки')
                tone = AMBER if session.finished else BLUE
            key = self.flow.state.key(row['channel_id'], row['video_id'])
            values = [row['video_id'], (row.get('comment_text') or plan_text.get(row['video_id']) or '—').replace('\n', ' '),
                      status, 'Открыть ↗' if check == 'found' and row.get('comment_id') else '—']
            for j, value in enumerate(values):
                table.setItem(i, j, table_item(value, BLUE if j == 3 and check == 'found' else tone if j == 2 else None,
                                                key if j == 0 else None))
        table.blockSignals(False)
        archive = self.archive_table
        archive_rows = [r for r in self.flow.state.archived_records
                        if channel and r['channel_id'] == channel]
        archive.setRowCount(len(archive_rows))
        for i, row in enumerate(archive_rows):
            caption = ('Разрешён один повтор' if row.get('archive_reason') == 'user_authorized_retry'
                       else 'Удаление подтверждено пользователем')
            for j, val in enumerate((row['video_id'], caption,
                                      row.get('archived_at_utc', '')[:16].replace('T', ' '))):
                archive.setItem(i, j, table_item(val))
        self.archive_toggle.setText(f'Архив предыдущих публикаций ({archive.rowCount()})  '
                                    + ('▾' if self.archive_body.isVisible() else '▸'))
        for key, widget in self.history_stats.items():
            widget.setText(str(totals[key]))

    def closeEvent(self, event):
        if self.busy:
            self.closing_requested = True
            self.request_stop()
            event.ignore()
        else:
            event.accept()


def main(argv=None):
    parser = argparse.ArgumentParser(description=f'YouTube Comment Desk {__version__}')
    parser.add_argument('--demo', action='store_true')
    args = parser.parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    setTheme(Theme.DARK)
    app.setApplicationName('YouTube Comment Desk')
    if args.demo:
        # Demo without Windows storage/API: use the exact same presentation.
        class _MemoryFiles:
            directory = Path('.')
            def load_plan(self): return []
            def save_plan(self, jobs): pass
            def read(self, name, default=None): return default
            def write(self, name, value): pass
        files = _MemoryFiles()
        window = DeskWindow(CommentWorkflow(files, State(files)), demo=True)
        window.show()
        if os.environ.get('YT_DESK_SMOKE') == '1':
            QTimer.singleShot(500, app.quit)
        return app.exec()
    try:
        with InstanceLock(default_data_dir()):
            files = SessionFiles(default_data_dir())
            profiles = ProfileStore(files)
            profile = profiles.active
            flow = CommentWorkflow(ProfileFiles(files, profile['id']), State(files),
                                   profile_id=profile['id'], expected_channel_id=profile['channel_id'])
            window = DeskWindow(flow, profiles=profiles)
            window.show()
            return app.exec()
    except (OSError, ValueError) as exc:
        QMessageBox.critical(None, 'Не удалось открыть YouTube Comment Desk', str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
