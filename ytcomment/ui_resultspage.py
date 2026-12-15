from pathlib import Path

from PySide6.QtWidgets import (
    QWidget,
)
from qfluentwidgets import (
    PushButton, ComboBox, CheckBox,
)


BASE = Path(__file__).resolve().parent.parent
from .ui_components import (
    label, vbox, hbox, surface, page_view, page_intro,
    stat_card, make_table,
)

class ResultsPage:
    def _build_history(self):
        self.history_page, lay = page_view('historyInterface')
        page_intro(lay, '02  /  Контроль отправок', 'Результаты сеанса',
                   'Результаты исчезнут при выходе. После перезапуска прошлые публикации не проверяются.')
        stats = QWidget()
        strip = hbox(stats, gap=12)
        self.history_stats = {}
        for head, key in [('АКТУАЛЬНЫЕ', 'active'), ('НАЙДЕНЫ', 'found'),
                           ('НЕ НАЙДЕНЫ', 'missing'), ('ОШИБКИ API', 'errors')]:
            card, val = stat_card(head)
            self.history_stats[key] = val
            strip.addWidget(card, 1)
        lay.addWidget(stats)
        panel = surface(padding=18)
        bar = QWidget()
        actions = hbox(bar)
        self.verify_btn = self.action_button('Проверить комментарии по ID', self.check_history, primary=True)
        actions.addWidget(self.verify_btn)
        self.history_filter = ComboBox()
        self.history_filter.addItems(['Текущий пакет', 'Все актуальные', 'Проблемные'])
        self.history_filter.setCurrentIndex(1)  # history remains visible without an active plan
        self.history_filter.currentIndexChanged.connect(lambda *_: self.refresh_history())
        actions.addWidget(self.history_filter)
        actions.addStretch()
        panel.layout().addWidget(bar)
        self.history_table = make_table(['Видео', 'Комментарий', 'Статус', 'Ссылка'], [165, 320, 210, 160], [1, 2])
        self.history_table.cellClicked.connect(self.history_clicked)
        self.history_table.itemSelectionChanged.connect(self.history_selected)
        self.history_table.cellDoubleClicked.connect(self.history_double_clicked)
        panel.layout().addWidget(self.history_table)
        self.detail_label = label('Выбери запись для сведений о последней проверке.', 'description')
        panel.layout().addWidget(self.detail_label)
        lay.addWidget(panel)
        self.tools_toggle = PushButton('Дополнительные действия  ▸')
        self.tools_toggle.clicked.connect(lambda: self.toggle_section(self.tools_body, self.tools_toggle, 'Дополнительные действия'))
        lay.addWidget(self.tools_toggle)
        self.tools_body = surface(padding=18)
        self.tools_body.layout().addWidget(label('Восстановление и контроль', 'section'))
        self.tools_body.layout().addWidget(label('Автоматическое восстановление включается в подтверждённый пакет. Ручные действия нужны только для исключений и неоднозначных результатов.', 'description'))
        actions = QWidget()
        advanced = vbox(actions, gap=8)
        primary_row = QWidget()
        buttons = hbox(primary_row)
        buttons.addWidget(self.action_button('Выделить не найденные', self.select_missing))
        buttons.addWidget(self.action_button('Ручной допуск к повтору', self.approve_missing_retries))
        buttons.addStretch()
        advanced.addWidget(primary_row)
        secondary_row = QWidget()
        buttons = hbox(secondary_row)
        buttons.addWidget(self.action_button('Подтвердить ручное удаление', self.confirm_deleted_selected))
        buttons.addWidget(self.action_button('Разобрать неопределённую запись', self.resolve_selected))
        buttons.addStretch()
        advanced.addWidget(secondary_row)
        self.tools_body.layout().addWidget(actions)
        monitor = QWidget()
        row = hbox(monitor)
        self.monitor_toggle = CheckBox('Автоматически проверять историю')
        self.monitor_toggle.setChecked(not self.demo)
        self.monitor_toggle.toggled.connect(lambda *_: self.schedule_monitor())
        self.monitor_choice = ComboBox()
        self.monitor_choice.addItems(['15', '30', '60', '120'])
        self.monitor_choice.setCurrentIndex(2)
        self.monitor_choice.currentIndexChanged.connect(lambda *_: self.schedule_monitor())
        row.addWidget(self.monitor_toggle)
        row.addStretch()
        row.addWidget(label('Интервал, мин:', 'small'))
        row.addWidget(self.monitor_choice)
        self.tools_body.layout().addWidget(monitor)
        self.tools_body.setVisible(False)
        lay.addWidget(self.tools_body)
        self.archive_toggle = PushButton('Архив предыдущих публикаций  ▸')
        self.archive_toggle.clicked.connect(lambda: self.toggle_section(self.archive_body, self.archive_toggle, 'Архив предыдущих публикаций'))
        self.archive_toggle.hide()
        self.archive_body = surface(padding=18)
        self.archive_body.layout().addWidget(label('Архив не участвует в проверке текущих публикаций.', 'description'))
        self.archive_table = make_table(['Видео', 'Причина переноса', 'Дата (UTC)'], [190, 330, 180], [1])
        self.archive_table.setMinimumHeight(220)
        self.archive_body.layout().addWidget(self.archive_table)
        self.archive_body.setVisible(False)
        lay.addWidget(self.archive_body)
        self.monitor_status = label(self.last_monitor, 'small')
        self.history_footer = label('Готово к работе', 'footer')
        lay.addWidget(self.monitor_status)
        lay.addWidget(self.history_footer)

