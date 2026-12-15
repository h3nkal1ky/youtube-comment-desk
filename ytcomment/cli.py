import argparse
import sys
from pathlib import Path
from .api import ApiError, authorize, forget_login
from .engine import Engine, STATUS_LABELS, history_status, reason_text
from .models import read_jobs, read_paired_jobs, read_results, export_results, video_id_from_url
from .session import SessionFiles
from .storage import State, InstanceLock, default_data_dir
from .scanner import StopRequested

BASE = Path(__file__).resolve().parent.parent


def parser():
    result = argparse.ArgumentParser(description='YouTube Comment Desk 2.3.1 — проверка сохранённых комментариев по ID')
    source = result.add_mutually_exclusive_group()
    source.add_argument('--input', type=Path, help='Готовая таблица CSV/TSV или JSON')
    source.add_argument('--comments-file', type=Path, help='TXT: один комментарий на строку')
    result.add_argument('--urls-file', type=Path, help='TXT: одна ссылка на строку')
    result.add_argument('--dry-run', action='store_true', help='Только формат и пары; без сети и поиска комментариев')
    result.add_argument('--credentials', type=Path, default=BASE / 'credentials.json')
    result.add_argument('--delay', type=float, default=5)
    result.add_argument('--daily-budget', type=int, default=10000)
    result.add_argument('--scan-pages', type=int, default=500, help='Устаревший параметр: игнорируется в версии 2.3.1')
    actions = result.add_mutually_exclusive_group()
    actions.add_argument('--preflight', action='store_true', help='Живая проверка YouTube без публикации')
    actions.add_argument('--import-results', type=Path)
    actions.add_argument('--export-results', type=Path)
    actions.add_argument('--history', action='store_true')
    actions.add_argument('--blacklist-add')
    actions.add_argument('--blacklist-remove')
    actions.add_argument('--blacklist-list', action='store_true')
    actions.add_argument('--logout', action='store_true')
    actions.add_argument('--resolve', help='Видео с неопределённым результатом после ручной сверки')
    result.add_argument('--channel')
    result.add_argument('--resolution', choices=['sent', 'retry'])
    result.add_argument('--comment-id', default='')
    return result


def run(args):
    if bool(args.comments_file) != bool(args.urls_file):
        raise ValueError('Нужны оба файла: --comments-file comments.txt --urls-file links.txt')
    if args.input and args.comments_file:
        raise ValueError('Выберите одну таблицу или два TXT')
    management = any((args.import_results, args.export_results, args.history, args.blacklist_add,
                      args.blacklist_remove, args.blacklist_list, args.logout, args.resolve))
    if management and (args.input or args.comments_file or args.dry_run):
        raise ValueError('Команды управления и работа с планом запускаются отдельно')
    jobs = read_paired_jobs(args.comments_file, args.urls_file) if args.comments_file else read_jobs(args.input) if args.input else None
    if args.dry_run:
        jobs = jobs if jobs is not None else read_jobs(BASE / 'comments.csv')
        for i, job in enumerate(jobs, 1):
            print(f'{i}. {job.url}\n{job.comment}\n')
        print(f'Проверено пар: {len(jobs)}. Наличие ваших комментариев и доступность видео ещё не проверялись.')
        return 0
    with InstanceLock(default_data_dir()):
        files = SessionFiles(default_data_dir())
        state = State(files)
        if args.import_results:
            rows = read_results(args.import_results)
            state.import_results(rows)
            print(f'Импортировано/обработано записей: {len(rows)}')
            return 0
        if args.export_results:
            export_results(args.export_results, state.records.values())
            print('Экспорт сохранён без шифрования; исходное хранилище не изменено.')
            return 0
        if args.history:
            for row in state.records.values():
                print(row['channel_id'], row['video_id'], STATUS_LABELS[history_status(row)], reason_text(row['code']))
            return 0
        if args.blacklist_add or args.blacklist_remove:
            value = args.blacklist_add or args.blacklist_remove
            value = value if value.startswith('UC') and len(value) == 24 else video_id_from_url(value)
            state.blacklist(value, bool(args.blacklist_remove))
            return 0
        if args.blacklist_list:
            print(state.data['blacklist'])
            return 0
        if args.logout:
            forget_login(args.credentials)
            print('Локальный вход удалён. Отзыв доступа на стороне Google — в настройках аккаунта.')
            return 0
        if args.resolve:
            if not args.channel or not args.resolution:
                raise ValueError('Нужны --channel и --resolution')
            phrase = 'ОПУБЛИКОВАНО' if args.resolution == 'sent' else 'РАЗРЕШИТЬ ПОВТОР'
            print(f'Канал {args.channel}; видео {args.resolve}. Сначала вручную проверьте YouTube.')
            if input(f'Введите {phrase}\n> ').strip() == phrase:
                state.resolve(args.channel, video_id_from_url(args.resolve), args.resolution, args.comment_id)
            return 0
        jobs = jobs if jobs is not None else files.load_plan()
        if not jobs:
            raise ValueError('Нет плана. Укажите --comments-file / --urls-file либо --input')
        Engine(state, None, args.daily_budget, args.delay, max_scan_pages=args.scan_pages)
        files.save_plan(jobs)
        api = authorize(args.credentials)
        engine = Engine(state, api, args.daily_budget, args.delay, max_scan_pages=args.scan_pages,
                        emit=lambda v, s, c: print(f'{v}: {STATUS_LABELS[s]} — {reason_text(c)}'))
        batch = engine.preflight(jobs)
        print(f'\nКанал: {batch.channel.title} ({batch.channel.id})')
        for i, item in enumerate(batch.items, 1):
            print(f'{i}. [{STATUS_LABELS[item.status]}] {item.job.url}\n{item.job.comment}\n{reason_text(item.code)}')
        print(f'К отправке: {len(batch.ready)}. Чужие комментарии не сканируются.')
        print('Для новых видео используется локальная история; ранее отправленные проверяются по ID. Вне программы не комментируйте.')
        if args.preflight or not batch.ready:
            return 1 if batch.interrupted or any(i.status == 'unchecked' for i in batch.items) else 0
        phrase = f'ОТПРАВИТЬ {len(batch.ready)}'
        if input(f'Для публикации введите {phrase}\n> ').strip() != phrase:
            print('Отменено.')
            return 0
        engine.publish(batch)
        resolved = sum(bool(state.get(batch.channel.id, i.job.video_id) and state.get(batch.channel.id, i.job.video_id)['status'] == 'sent') for i in batch.ready)
        print(f'Уже есть или опубликовано: {resolved}/{len(batch.ready)}. Проверьте историю и причины пропусков.')
        return 0 if resolved == len(batch.ready) else 1


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (KeyboardInterrupt, StopRequested):
        print('Остановлено. Прерванная отправка потребует сверки.', file=sys.stderr)
        return 130
    except EOFError:
        print('Нет подтверждения; отправка отменена.', file=sys.stderr)
        return 1
    except (OSError, ValueError, ApiError) as exc:
        print(f'Ошибка: {exc}', file=sys.stderr)
        return 1
    except Exception as exc:
        print(f'Операция остановлена ({type(exc).__name__}). Проверьте сеть, настройки и историю.', file=sys.stderr)
        return 1
