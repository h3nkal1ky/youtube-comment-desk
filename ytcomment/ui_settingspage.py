from pathlib import Path

from PySide6.QtWidgets import (
    QWidget, QSpinBox,
)
from qfluentwidgets import (
    LineEdit,
)

from . import __version__

BASE = Path(__file__).resolve().parent.parent
from .ui_components import (
    label, hbox, surface, page_view, page_intro,
)

class SettingsPage:
    def _build_settings(self):
        self.settings_page, lay = page_view('settingsInterface')
        page_intro(lay, '03  /  Конфигурация', 'Настройки',
                   'OAuth, лимиты, текущий сеанс и чёрный список.')
        auth = surface(padding=20)
        auth.layout().addWidget(label('Google OAuth', 'section'))
        self.credential_edit = LineEdit()
        self.credential_edit.setText(str(self.credentials_path))
        self.credential_edit.setReadOnly(True)
        auth.layout().addWidget(self.credential_edit)
        row = QWidget()
        actions = hbox(row)
        actions.addWidget(self.action_button('Выбрать credentials.json', self.choose_credentials))
        actions.addWidget(self.action_button('Выйти из Google', self.logout))
        actions.addWidget(self.action_button('Отключить текущий профиль', self.remove_active_account))
        actions.addStretch()
        auth.layout().addWidget(row)
        lay.addWidget(auth)
        config = surface(padding=20)
        config.layout().addWidget(label('Параметры запросов', 'section'))
        line = QWidget()
        buttons = hbox(line)
        buttons.addWidget(label('Пауза между отправками, сек.', 'small'))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 120)
        self.delay_spin.setValue(5)
        buttons.addWidget(self.delay_spin)
        buttons.addSpacing(20)
        buttons.addWidget(label('Дневной локальный бюджет API', 'small'))
        self.budget_spin = QSpinBox()
        self.budget_spin.setRange(1, 1000000)
        self.budget_spin.setSingleStep(1000)
        self.budget_spin.setValue(10000)
        buttons.addWidget(self.budget_spin)
        buttons.addStretch()
        config.layout().addWidget(line)
        lay.addWidget(config)
        data = surface(padding=20)
        data.layout().addWidget(label('История и перенос данных', 'section'))
        row = QWidget()
        actions = hbox(row)
        actions.addWidget(self.action_button('Импортировать историю', self.import_history))
        actions.addWidget(self.action_button('Экспортировать историю', self.export_history))
        actions.addStretch()
        data.layout().addWidget(row)
        data.layout().addWidget(label('После выхода остаются только настройки, профили и вход в Google. Экспорт JSON/CSV сохраняется без шифрования.', 'small'))
        lay.addWidget(data)
        blocked = surface(padding=20)
        blocked.layout().addWidget(label('Чёрный список', 'section'))
        self.blacklist_info = label('Видео: нет\nКаналы: нет', 'small')
        blocked.layout().addWidget(self.blacklist_info)
        self.blacklist_edit = LineEdit()
        self.blacklist_edit.setPlaceholderText('ID канала UC… или ссылка / ID видео')
        blocked.layout().addWidget(self.blacklist_edit)
        row = QWidget()
        actions = hbox(row)
        actions.addWidget(self.action_button('Заблокировать', lambda: self.change_block(False), primary=True))
        actions.addWidget(self.action_button('Удалить из списка', lambda: self.change_block(True)))
        actions.addStretch()
        blocked.layout().addWidget(row)
        lay.addWidget(blocked)
        lay.addWidget(label('YouTube Comment Desk ' + __version__ + ' · PySide6 / Fluent Widgets · API-публикация только после подтверждения.', 'small'))


    def bind_preferences(self):
        # Fixed allowlist. Text fields, selected videos and paths are excluded.
        from PySide6.QtCore import QSettings
        prefs = QSettings("YouTubeTools", "Desk")
        def bind(name, widget, getter, setter, signal, kind=int):
            try:
                setter(prefs.value(name, getter(), type=kind))
            except (ValueError, TypeError, OverflowError):
                pass
            signal.connect(lambda value: prefs.setValue(name, value))

        for key, spin in [("budget", self.budget_spin), ("delay", self.delay_spin)]:
            bind(key, spin, spin.value, spin.setValue, spin.valueChanged)
        bind("interval", self.monitor_choice, self.monitor_choice.currentIndex,
             self.monitor_choice.setCurrentIndex, self.monitor_choice.currentIndexChanged)
