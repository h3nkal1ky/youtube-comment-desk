import webbrowser
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QItemSelectionModel
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QMessageBox, QInputDialog,
)

from .engine import reason_text
from .models import (
    comment_url,
)

BASE = Path(__file__).resolve().parent.parent

class ResultActions:
    def _selected_history_keys(self):
        return [self.history_table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole)
                for i in self.history_table.selectionModel().selectedRows()]

    def history_selected(self):
        keys = self._selected_history_keys()
        if not keys:
            self.detail_label.setText('Выбери запись для сведений о последней проверке.')
            return
        row = self.flow.state.records.get(keys[0])
        if not row:
            return
        checked = row.get('last_check_at_utc') or 'не выполнялась'
        self.detail_label.setText(f"{row['video_id']}  ·  Последняя проверка: {checked}  ·  "
                                  f"{reason_text(row.get('last_check_code') or row.get('code', ''))}")

    def history_clicked(self, row_index, col):
        if col != 3:
            return
        key = self.history_table.item(row_index, 0).data(Qt.ItemDataRole.UserRole)
        record = self.flow.state.records.get(key)
        if record and record.get('last_check_status') == 'found' and record.get('comment_id'):
            webbrowser.open(comment_url(record['video_id'], record['comment_id']))

    def history_double_clicked(self, row_index, col):
        self.history_clicked(row_index, 3)

    def select_missing(self):
        self.history_filter.setCurrentIndex(2)
        self.refresh_history()
        table = self.history_table
        table.clearSelection()
        count = 0
        for i in range(table.rowCount()):
            key = table.item(i, 0).data(Qt.ItemDataRole.UserRole)
            record = self.flow.state.records.get(key)
            if record and record.get('last_check_status') == 'missing':
                model_index = table.model().index(i, 0)
                table.selectionModel().select(
                    model_index,
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                count += 1
        self.status(f'Найдено записей без подтверждения API: {count}. Это не доказательство удаления.')

    def approve_missing_retries(self):
        self.require_live()
        if not self.flow.channel_id:
            raise ValueError('Сначала проверь план или историю, чтобы подтвердить текущий Google-канал')
        rows = self.flow.retry_candidates()
        if not rows:
            self.notice('Нет подходящих записей',
                        'В текущем пакете пока нет комментариев с двумя ответами API «не найден», допущенных к повтору.')
            return
        if not self.confirm('Разрешить один повтор?',
                f'Видео: {len(rows)}. Два ответа API не подтвердили наличие сохранённых комментариев. '
                'Отсутствие в API не гарантирует удаление.\n\n'
                'Старые ID останутся в архиве; эта кнопка ничего не отправляет. '
                'Дальше потребуется заново проверить план и отдельно подтвердить публикацию.',
                'Разрешить повтор'):
            return
        entries = [(r['channel_id'], r['video_id'], r['comment_id']) for r in rows]
        count = self.flow.approve_retries(entries)
        self.refresh()
        self.status(f'Допущены {count} видео к повтору текущих ID. Архив сохранён; перепроверяю план.')
        QTimer.singleShot(0, lambda: self.guard(self.check_plan))

    def confirm_deleted_selected(self):
        self.require_live()
        keys = self._selected_history_keys()
        rows = [self.flow.state.records[k] for k in keys if k in self.flow.state.records]
        if not rows:
            raise ValueError('Выдели хотя бы одну запись в истории')
        if any(r['status'] not in {'sent', 'unknown'} or not r.get('comment_id') for r in rows):
            raise ValueError('В наборе есть записи без сохранённого ID')
        if not self.confirm('Подтвердить ручное удаление?',
                f'Выбрано записей: {len(rows)}. Подтверждай только если лично удалил эти комментарии с YouTube. '
                'Старые ID будут сохранены в архиве; отправка сама не начнётся.', 'Подтвердить удаление'):
            return
        self.flow.state.confirm_manual_deletions([(r['channel_id'], r['video_id'], r['comment_id']) for r in rows])
        self.flow.invalidate()
        self.refresh()
        self.status('Подтверждённые пользователем удаления перенесены в архив.')

    def resolve_selected(self):
        keys = self._selected_history_keys()
        if len(keys) != 1:
            raise ValueError('Выбери ровно одну неопределённую запись')
        record = self.flow.state.records.get(keys[0])
        if not record or record['status'] != 'unknown':
            raise ValueError('Ручная сверка нужна только для неопределённой отправки')
        choice = QMessageBox(self)
        choice.setWindowTitle('Ручная сверка')
        choice.setText('Комментарий действительно опубликован на YouTube?')
        choice.setInformativeText('Сначала проверь комментарий вручную. Ответ «Нет» снимает локальную блокировку.')
        choice.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
        reply = choice.exec()
        if reply == QMessageBox.StandardButton.Cancel:
            return
        resolution = 'sent' if reply == QMessageBox.StandardButton.Yes else 'retry'
        phrase = 'ОПУБЛИКОВАНО' if resolution == 'sent' else 'РАЗРЕШИТЬ ПОВТОР'
        value, ok = QInputDialog.getText(self, 'Защита от случайного решения', f'Для подтверждения введи: {phrase}')
        if not ok or value.strip() != phrase:
            return
        self.flow.state.resolve(record['channel_id'], record['video_id'], resolution, record['comment_id'])
        self.flow.invalidate()
        self.refresh()

    def verified_links(self):
        return self.flow.verified_links()

    def copy_verified_links(self):
        links = self.verified_links()
        if not links:
            raise ValueError('У выбранного канала пока нет подтверждённых по ID комментариев.')
        QApplication.clipboard().setText('\n'.join(links))
        self.status(f'Скопировано ссылок: {len(links)}')

    def export_verified_links(self):
        links = self.verified_links()
        if not links:
            raise ValueError('У выбранного канала пока нет подтверждённых по ID ссылок.')
        name, _ = QFileDialog.getSaveFileName(self, 'Экспорт подтверждённых ссылок', 'links.txt', 'TXT (*.txt)')
        if name:
            Path(name).write_text('\n'.join(links) + '\n', encoding='utf-8')
            self.status(f'Сохранено ссылок: {len(links)}')

