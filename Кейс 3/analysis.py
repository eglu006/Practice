import csv
import io
import random
import re
import statistics
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT / 'db.zip'
csv.field_size_limit(10_000_000)


def rows(archive, table):
    with archive.open(f'db/db_structure/{table}.csv') as f:
        columns = f.read().decode('utf-8-sig').splitlines()[0].split(';')
    with archive.open(f'db/{table}.csv') as f:
        text = io.TextIOWrapper(f, encoding='utf-8-sig', newline='')
        yield from csv.DictReader(text, fieldnames=columns, delimiter=';')


def save(name, headers, data):
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, delimiter=';')
        writer.writerow(headers)
        writer.writerows(data)


def main():
    if not DB.is_file():
        raise SystemExit(f'Не найден архив: {DB}')

    with zipfile.ZipFile(DB) as z:
        orders = list(rows(z, 'orders'))
        paid, trials, trial_counts = {}, {}, Counter()

        for order in orders:
            if order['status'] != 'paid':
                continue
            uid = order['user_id']
            when = datetime.fromisoformat(order['created_at'])
            if order['trial'] == 't':
                trial_counts[uid] += 1
                trials[uid] = min(trials.get(uid, when), when)
            elif order['trial'] == 'f' and float(order['amount']) > 0:
                paid[uid] = min(paid.get(uid, when), when)

        users_n = no_trial = matched = 0
        for user in rows(z, 'users'):
            users_n += 1
            uid = user['id']
            if uid in paid:
                matched += 1
                no_trial += uid not in trials and not user['trial_used_at']
        if matched != len(paid):
            raise ValueError(f'Не все покупки связались с users.csv: {matched} из {len(paid)}')

        delays = [(when - trials[uid]).total_seconds() / 86400 for uid, when in paid.items() if uid in trials and when >= trials[uid]]

        last_order = max(datetime.fromisoformat(o['created_at']) for o in orders)

        mature = [uid for uid, start in trials.items() if start <= last_order - timedelta(days=30)]

        converted = sum(uid in paid and trials[uid] <= paid[uid] <= trials[uid] + timedelta(days=30) for uid in mature)
        
        repeated = sum(n > 1 for n in trial_counts.values())

        save('Покупки.csv', ['Показатель', 'Количество', 'Пояснение'], [
            ['Аккаунты', users_n, 'Все записи из users.csv, в том числе гостевые'],
            ['Покупатели', len(paid), 'Есть оплата обычного тарифа на сумму больше нуля'],
            ['Без признаков пробного периода', no_trial, 'Нет оплаченной пробной покупки и пустое поле trial_used_at'],
            ['Купили обычный тариф после пробного периода', len(delays), 'Первая обычная покупка была не раньше первой пробной'],
            ['Остальные покупатели', len(paid) - no_trial - len(delays), 'Покупка была раньше пробного периода или есть другие его признаки'],
        ])

        save('Триал.csv', ['Показатель', 'Значение', 'Пояснение'], [
            ['Пользователи с оплаченным пробным периодом', len(trials), 'Уникальные user_id с оплаченной пробной покупкой'],
            ['Медианный срок до обычной покупки, дней', round(statistics.median(delays), 3) if delays else '', 'Считал только тех, кто купил после пробного периода'],
            ['Купили через 3–4 дня', sum(3 <= d <= 4 for d in delays), 'Обычная покупка была через 72–96 часов после начала'],
            ['Пробные периоды с полными 30 днями наблюдения', len(mature), 'Начались за 30 дней или раньше до последнего заказа'],
            ['Купили в течение этих 30 дней', converted, 'Первая обычная покупка после начала пробного периода'],
            ['Аккаунты с повторной оплатой пробного периода', repeated, 'Больше одной оплаченной пробной покупки; это не доказывает обман'],
        ])

        selected = [o for o in orders if o['provider_id'] == '2' and o['trial'] == 'f' and o['pre_payment'] == 'f']
        statuses = Counter(o['status'] for o in selected)
        old_pending = sum(o['status'] == 'pending' and datetime.fromisoformat(o['created_at']) < last_order - timedelta(days=7) for o in selected)

        save('Оплата.csv', ['Показатель', 'Количество', 'Пояснение'], [
            ['Заказы в выборке', len(selected), 'Фильтр: provider_id=2, trial=f, pre_payment=f'],
            ['Оплачены', statuses['paid'], 'В базе status=paid'],
            ['Не оплачены', statuses['failed'], 'В базе status=failed; причина неизвестна'],
            ['Пока ждут оплаты', statuses['pending'], 'В базе status=pending'],
            ['Ждут оплаты больше 7 дней', old_pending, 'Сравнил дату заказа с последним заказом в выгрузке'],
        ])

        views, view_users, dates = 0, set(), []
        for row in rows(z, 'adv_view_history'):
            views += 1
            view_users.add(row['user_id'])
            dates.append(row['created_at'][:10])

        with z.open('db/db_structure/user_connection_logs.csv') as f:
            connection_fields = f.read().decode('utf-8-sig').splitlines()[0].split(';')

        byte_fields = [x for x in connection_fields if any(k in x.lower() for k in ('byte', 'traffic', 'upload', 'download', 'rx', 'tx'))]
        free_subs = sum(row['product_id'] == '1' for row in rows(z, 'subscribe'))

        save('Трафик.csv', ['Показатель', 'Значение', 'Пояснение'], [
            ['Просмотры рекламы', views, 'Все записи из adv_view_history.csv'],
            ['Пользователи, которые смотрели рекламу', len(view_users), 'Уникальные user_id'],
            ['Просмотров в среднем на пользователя', round(views / len(view_users), 2), 'За весь период, не за один день'],
            ['Период данных по просмотрам', f'{min(dates)} — {max(dates)}', 'По полю created_at'],
            ['Счётчики переданных байт', len(byte_fields), 'В схеме логов подключений таких полей нет'],
            ['Можно рассчитать подходящий лимит', 'Нет', 'В выгрузке нет объёма трафика по пользователям'],
            ['Записи подписок на бесплатный тариф', free_subs, 'Строки subscribe.csv с product_id=1'],
        ])

        ga4 = Counter()
        for user in rows(z, 'users'):
            value = user.get('ga4_client_id', '').strip().lower()
            if value and value not in ('null', '<nil>'):
                ga4[value] += 1

        shared_ga4 = sum(n > 1 for n in ga4.values())
        extra_ga4 = sum(n - 1 for n in ga4.values() if n > 1)
        device_users = defaultdict(set)
        device_rows = 0

        for device in rows(z, 'devices'):
            device_rows += 1
            key, uid = device['device_identifier'].strip().lower(), device['user_id'].strip()
            if key and uid and key not in ('null', '<nil>'):
                device_users[key].add(uid)

        shared = [ids for ids in device_users.values() if len(ids) > 1]

        ad_ids = sum(1 for _ in rows(z, 'advertising_ids'))

        save('Аккаунты.csv', ['Показатель', 'Значение', 'Пояснение'], [
            ['Аккаунты', users_n, 'Все записи из users.csv'],
            ['Одинаковый GA4 ID у нескольких аккаунтов', shared_ga4, f'Всего {extra_ga4} дополнительных связей с user_id'],
            ['Записи об устройствах', device_rows, 'Все записи из devices.csv'],
            ['Разные заполненные device_identifier', len(device_users), 'Каждое значение связано хотя бы с одним аккаунтом'],
            ['device_identifier совпадает у аккаунтов', len(shared), f'{sum(len(v)-1 for v in shared)} лишних связей; максимум {max(map(len, device_users.values()))} аккаунтов на одно значение'],
            ['Записи Advertising ID', ad_ids, 'Есть id и дата, но нет user_id для связи с аккаунтом'],
            ['Повторные пробные покупки на одном аккаунте', 'См. Триал.csv', 'Не показывает, завёл ли человек новый аккаунт'],
        ])

        with tempfile.TemporaryFile(suffix='.zip') as tmp:
            with z.open('db/logs.zip') as source:
                while chunk := source.read(8 * 1024 * 1024):
                    tmp.write(chunk)

            tmp.seek(0)

            with zipfile.ZipFile(tmp) as logs:
                archives = [x for x in logs.infolist() if x.filename.lower().endswith('.zip')]
                sample = sorted(random.Random(42).sample(archives, min(60, len(archives))), key=lambda x: x.filename)
                patterns = {
                    'Отключение из-за лимита трафика': rb'Realtime disconnect received[^\n]*trafficLimitReached',
                    'Ошибка загрузки настроек 400': rb'Error getting server config:[^\n]*status=400',
                    'Ошибка при возвращении в приложение': rb'Exception occurred on app resumed',
                }

                counts = Counter()
                
                for item in sample:
                    found = set()
                    with zipfile.ZipFile(io.BytesIO(logs.read(item))) as user_zip:
                        for file in user_zip.infolist():
                            name = file.filename.lower()
                            if file.is_dir() or name in ('vpn_access_log.txt', 'vpn_error_log.txt'):
                                continue
                            if name.endswith(('.txt', '.log', '.json')):
                                content = user_zip.read(file)
                                found.update(label for label, pattern in patterns.items()
                                             if label not in found and re.search(pattern, content))
                    counts.update(found)

        save('Ошибки.csv', ['Сообщение', 'Архивов с сообщением', 'Проверено архивов'],
             [(label, counts[label], len(sample)) for label in patterns])

        sources = [
            ['Покупка без пробного периода', 'db/orders.csv; db/users.csv', 'status; trial; amount; user_id; trial_used_at', 'Оплаченные покупки и отметка о пробном периоде'],
            ['Покупка после пробного периода', 'db/orders.csv; db/users.csv; db/product_trial.csv', 'trial; status; created_at; duration_days', 'Сроки и доля покупок после пробного периода'],
            ['Долгие ожидания оплаты', 'db/orders.csv', 'provider_id; trial; pre_payment; status; created_at', 'Статусы выбранной группы заказов'],
            ['Ошибки приложения', 'db/logs.zip', 'Текстовые *.log и *.txt', 'Три ошибки в случайной выборке из 60 архивов'],
            ['Лимит трафика', 'db/adv_view_history.csv, db/user_connection_logs_02_26.csv, db/user_connection_logs_03_04_26.csv, db/user_connection_logs_05_26.csv, db/user_connection_logs_06_26.csv, db/user_connection_logs_07_26.csv, db/user_connection_logs_08_26.csv, db/user_connection_logs_09_26.csv, db/db_structure/user_connection_logs.csv', 'user_id, created_at, node_id, subscribe_id', 'Просмотры рекламы и записи подключений. Счётчиков байт нет'],
            ['Срок на бесплатном тарифе', 'db/product.csv; db/subscribe.csv', 'product_id; amount; created_at; expired_time', 'Бесплатный тариф есть, но подписок product_id=1 в выгрузке нет'],
            ['Повторные аккаунты', 'db/orders.csv; db/users.csv; db/devices.csv; db/advertising_ids.csv', 'trial; user_id; ga4_client_id; device_identifier; id', 'Повторные пробные покупки и доступные ID; надёжной связи между новыми аккаунтами нет'],
        ]
        save('Источники.csv', ['Что проверял', 'Файлы внутри db.zip', 'Нужные поля', 'Что видно в данных'], sources)

    print('Готово: Источники.csv и таблицы.')


if __name__ == '__main__':
    main()
