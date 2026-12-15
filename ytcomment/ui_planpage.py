from pathlib import Path

from PySide6.QtWidgets import (
    QWidget,
)
from qfluentwidgets import (
    PushButton, ComboBox,
)


BASE = Path(__file__).resolve().parent.parent
from .ui_components import (
    label, hbox, surface, page_view, stat_card, make_table,
)

class PlanPage:
    def _build_plan(self):
        self.plan_page, lay = page_view('planInterface')
        hero = surface(name='hero', padding=22, gap=10)
        hero.layout().addWidget(label('YOUTUBE  /  COMMENT DESK', 'eyebrow'))
        hero.layout().addWidget(label('Публикация комментариев', 'pageTitle'))
        account_row = QWidget()
        r = hbox(account_row)
        r.addWidget(label('Канал:', 'description'))
        self.account_combo = ComboBox()
        self.account_combo.setMinimumWidth(250)
        self.account_combo.currentIndexChanged.connect(self.on_account_selected)
        r.addWidget(self.account_combo)
        r.addWidget(self.action_button('Добавить Google-канал', self.add_account))
        self.cancel_oauth_btn = PushButton('Отменить вход')
        self.cancel_oauth_btn.clicked.connect(self.request_stop)
        self.cancel_oauth_btn.hide()
        r.addWidget(self.cancel_oauth_btn)
        r.addStretch()
        hero.layout().addWidget(account_row)
        # Channel ID is kept in secure profile metadata, not displayed in the UI.
        self.account_combo.setToolTip('Выберите подключённый YouTube-канал')
        hero.layout().addWidget(label('План и результаты удаляются при выходе. После перезапуска приложение не распознаёт прошлые отправки.', 'small'))
        lay.addWidget(hero)
        self._build_import_inline(lay)
        stats = QWidget()
        bar = hbox(stats, gap=12)
        self.metrics = {}
        for title, key in [('ВИДЕО В ПАКЕТЕ', 'total'), ('НОВЫХ', 'ready'),
                           ('ВОССТАНОВЛЕНИЕ', 'recover'), ('УЖЕ ОТПРАВЛЕНО', 'sent'),
                           ('ОСТАТОК КВОТЫ', 'quota')]:
            card, val = stat_card(title)
            self.metrics[key] = val
            if key == 'quota':
                self.quota_reset_label = label('До сброса: —', 'small')
                self.quota_reset_label.setToolTip(
                    'Суточная квота YouTube Data API обновляется в 00:00 по тихоокеанскому времени (PT). '
                    'Остаток — локальная оценка бюджета Google Cloud-проекта, общая для каналов проекта.')
                card.layout().addWidget(self.quota_reset_label)
            bar.addWidget(card, 1)
        lay.addWidget(stats)
        data = surface(padding=18)
        data.layout().addWidget(label('Предварительная проверка и отправка', 'section'))
        data.layout().addWidget(label('При загрузке двух TXT проверка запускается сама. Новые и подходящие к восстановлению комментарии объединяются в одну очередь.', 'description'))
        actions = QWidget()
        r = hbox(actions)
        self.check_btn = self.action_button('Перепроверить пакет', self.check_plan)
        self.send_btn = self.action_button('Подтвердить и опубликовать', self.send, primary=True)
        self.stop_btn = PushButton('Остановить')
        self.stop_btn.clicked.connect(self.request_stop)
        r.addWidget(self.check_btn)
        r.addWidget(self.stop_btn)
        r.addStretch()
        r.addWidget(self.send_btn)
        data.layout().addWidget(actions)
        # Show the result above the table so no additional page navigation or
        # scrolling is needed to see the post-send verification summary.
        self.postcheck_label = label('После публикации: проверки ID через 5, 15, 45 и 120 секунд, без повторной отправки.', 'description')
        self.postcheck_label.setObjectName('postcheckStatus')
        data.layout().addWidget(self.postcheck_label)
        # Existing history export is also available on the primary workflow
        # screen. It includes all verified comments of the selected channel,
        # not only videos in the currently imported TXT batch.
        links_row = QWidget()
        links_actions = hbox(links_row)
        self.links_count_label = label('Подтверждённых ссылок текущего канала: 0', 'small')
        links_actions.addWidget(self.links_count_label)
        links_actions.addStretch()
        self.copy_all_links_btn = self.action_button('Скопировать все ссылки', self.copy_verified_links)
        self.download_links_btn = self.action_button('Скачать links.txt', self.export_verified_links)
        for button in (self.copy_all_links_btn, self.download_links_btn):
            button.setToolTip('Все подтверждённые по ID комментарии выбранного канала, включая прошлые пакеты')
            links_actions.addWidget(button)
        data.layout().addWidget(links_row)
        self.plan_table = make_table(['№', 'Видео', 'Комментарий', 'Статус', 'Подробности'],
                                     [44, 155, 280, 210, 260], [2, 4])
        self.plan_table.itemSelectionChanged.connect(self.on_plan_selection)
        data.layout().addWidget(self.plan_table)
        lay.addWidget(data)
        self.plan_footer = label('Загрузите два TXT-файла. Публикация не начинается без подтверждения.', 'footer')
        lay.addWidget(self.plan_footer)
        self.reload_accounts()

    def _build_import_inline(self, lay):
        panel = surface(padding=17)
        panel.layout().addWidget(label('1. Загрузка двух TXT-файлов', 'section'))
        panel.layout().addWidget(label('Первый комментарий соответствует первой ссылке. Пустые строки игнорируются.', 'description'))
        row = QWidget()
        actions = hbox(row, gap=12)
        self.pair_labels = {}
        for kind, title in [('comments', 'Комментарии.txt'), ('urls', 'Ссылки.txt')]:
            block = surface(padding=12, gap=4)
            block.layout().addWidget(self.action_button('Выбрать ' + title, lambda kind=kind: self.choose_txt(kind)))
            filename = label('Файл не выбран', 'small')
            self.pair_labels[kind] = filename
            block.layout().addWidget(filename)
            actions.addWidget(block, 1)
        panel.layout().addWidget(row)
        self.import_feedback = label('После выбора второго файла программа соберёт и проверит пакет.', 'small')
        panel.layout().addWidget(self.import_feedback)
        self.saved_plan_notice = label('', 'description')
        panel.layout().addWidget(self.saved_plan_notice)
        opt_row = QWidget()
        actions = hbox(opt_row)
        # The main workflow intentionally accepts only an explicit pair of TXT files.
        # Structured import / saved-plan restoration remain available to core clients.
        actions.addWidget(self.action_button('Сбросить файлы', self.clear_pair_selection))
        actions.addStretch()
        panel.layout().addWidget(opt_row)
        lay.addWidget(panel)

