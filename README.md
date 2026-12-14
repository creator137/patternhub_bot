# allsewpattern

Сервис по подбору выкроек: Telegram-бот, Mini App и справочник поставщиков.

Актуальная политика расширенного каталога: [аудит поставщиков](docs/SUPPLIERS_AUDIT.md).
Все 88 включённых поставщиков из согласованного списка подключены к общей модели каталога.
Два перепрофилированных домена отключены. EasySew загружается частично: сам сайт
возвращает 404 на части страниц; для него reconciliation отсутствующих товаров запрещён.
Фильтры: поиск, бренд, тип изделия, аудитория, скидки, бесплатные, для начинающих,
трикотаж; доступны сортировки, в том числе «От новых к старым».
Отдельного фильтра «За последние 60 дней» в публичном интерфейсе нет.
Видимость и порядок настраиваются в админке. Бренды отсортированы по алфавиту.
У всех поставщиков сохранён прямой переход в магазин. Добавление нового URL в админке
само по себе не создаёт парсер для произвольной платформы.

Адаптеры WooCommerce/WordPress, Tilda, Vigbo, OpenCart, Bitrix, Next.js, Taplink,
VirtueMart и индивидуальных витрин работают через существующий общий pipeline.
Примеры: `python -m app parse burdastyle`, `python -m app parse shkatulka_sew`.
Большие Burda и WordPress-каталоги сохраняют контрольные точки в `data/provider_crawls/`;
сбой не требует повторного скачивания уже проверенных страниц незавершённого обхода.
Реальные ID товара имеют приоритет: две выкройки на одной странице комплекта сохраняются
отдельно, URL служит уникальным запасным ключом только без ID. Миграция сохраняет
ID записей, избранное, overrides и связи с медиа. WooCommerce использует опубликованные
в `srcset` изображения подходящего размера вместо избыточно больших оригиналов.
Например: `python -m app parse bragar`. Доступные source codes и способы импорта:
[app/providers/suppliers.json](app/providers/suppliers.json).
Для подтверждённого предварительного crawl есть `python -m app.snapshots FILE --dry-run`
и `python -m app.snapshots FILE`; неполные и устаревшие snapshots отклоняются.
Исторические разделы README ниже описывают возможности внутренних моделей/API,
а фактическая видимость публичных фильтров определяется настройками админки.
Инструкции для действующего VPS: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Telegram Mini App

Витрина на Vue 3 + PrimeVue 4 и FastAPI работает поверх существующей SQLite. Запуск, админка, аудит и
ограничения описаны в [docs/MINIAPP.md](docs/MINIAPP.md).
Существующий CLI и aiogram-бот запускаются как раньше.

Для подключения Mini App к боту задайте `MINIAPP_URL` с публичным HTTPS-адресом
собранной витрины. При запуске бот настроит кнопку меню «Каталог», а в личном
чате `/start` также покажет кнопку открытия приложения. Без `MINIAPP_URL`
существующий интерфейс продолжает работать.

Администраторов задают через `ADMIN_USER_IDS` либо `ADMIN_USERNAMES`.
Username проверяется исключительно в подписанном Telegram `initData`; при первом
входе он привязывается к постоянному ID в SQLite. Подробности развёртывания:
[docs/MINIAPP.md](docs/MINIAPP.md#production-подключение-к-боту).

Локальный MVP Telegram-бота-агрегатора выкроек. Бот работает через long polling,
показывает каталог на команду `/start` и один раз сохраняет `chat_id` первого
тестового пользователя в SQLite. Повторные запуски и команды `/start` от других
пользователей выбранный `chat_id` не меняют.

Первые пять providers — VikiSews, Grasser, HelperSew, Studio Yusupova и SewItNow —
дополнены общими адаптерами новых поставщиков. Все сохраняют товары в единую таблицу.

## Требования

- Python 3.10–3.14
- Telegram-бот и его токен, полученный у [@BotFather](https://t.me/BotFather)

## Установка и запуск

Создайте и активируйте виртуальное окружение:

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Linux/macOS:

```bash
source .venv/bin/activate
```

Установите зависимости:

```bash
pip install -r requirements.txt
```

Создайте локальный файл настроек:

```bash
cp .env.example .env
```

В PowerShell вместо `cp` можно выполнить:

```powershell
Copy-Item .env.example .env
```

Вставьте токен в `.env`:

```env
BOT_TOKEN=ваш_токен_от_BotFather
```

Запустите бота:

```bash
python -m app
```

Затем откройте бота в Telegram и отправьте `/start`. Бот покажет главное меню.
Первый `chat_id` сохранится в `data/patternhub.sqlite3` и переживёт перезапуск.

## Каталог

Запустить синхронизацию источника:

```bash
python -m app parse vikisews
python -m app parse grasser
python -m app parse helpersew
python -m app parse studio_yusupova
python -m app parse sewitnow
```

Providers читают публичные серверные HTML/JSON-данные каталога. Закрытые сайтом
служебные endpoints не используются. Повторный запуск обновляет существующие
позиции по паре `source + source_product_id`, а при отсутствии ID — по
`source + product_url`; дубли не создаются. Если provider получил полный
snapshot источника, товары, исчезнувшие из текущего полного импорта,
помечаются `is_available = False` и пропадают из пользовательского каталога без
удаления из SQLite.

Статистика каталога:

```bash
python -m app catalog-stats
```

Просмотр нескольких товаров:

```bash
python -m app products --limit 10
```

Каталог и настройки находятся в одной SQLite БД `data/patternhub.sqlite3`.
Основные товарные данные хранятся колонками таблицы `products`; списки размеров
и ростов хранятся как JSON-текст. Из каталогов сейчас собираются ID источника,
название, бренд, нормализованная общая категория, URL, изображение, цена, старая
цена, валюта, аудитория, доступность и признаки скидки/бесплатности/новинки.
Размеры, рост, сложность и описание доступны на детальных страницах. Для
источников, где быстрый listing не содержит надежных признаков, можно запускать
отдельное обогащение уже сохраненных товаров:

```bash
python -m app enrich-details vikisews
```

Оно не заменяет обычный импорт и не запускает lifecycle reconciliation; это
maintenance-команда для дозаписи detail-признаков вроде трикотажа. Результаты
сохраняются пачками, размер пачки можно менять через `--batch-size`.

## Управление тестовым chat_id

Посмотреть выбранный идентификатор:

```bash
python -m app show-chat-id
```

Сбросить его, чтобы следующий `/start` выбрал нового пользователя:

```bash
python -m app reset-chat-id
```

Установить идентификатор вручную:

```bash
python -m app set-chat-id 123456789
```

Перед управляющими командами токен не требуется, но `.env` загружается, если он
есть. Путь к базе можно изменить параметром `DATABASE_PATH` в `.env`.

## Проверки

```bash
python -m unittest discover -s tests -v
```

## Структура

```text
app/
├── __main__.py          # CLI и точка входа
├── bot.py               # запуск long polling
├── config.py            # загрузка .env
├── database.py          # подключение и схема SQLite
├── models/
│   ├── categories.py    # общий справочник нормализации категорий
│   └── product.py       # общие ParsedProduct/Product и статистика
├── providers/
│   ├── base.py          # общий контракт источника
│   ├── registry.py      # реестр подключённых providers
│   ├── grasser.py       # source-specific provider Grasser
│   ├── helpersew.py     # source-specific provider HelperSew
│   ├── sewitnow.py      # source-specific provider SewItNow
│   ├── studio_yusupova.py
│   └── vikisews.py      # source-specific provider VikiSews
├── handlers/
│   ├── catalog.py       # Telegram UI общего каталога
│   └── start.py         # обработчик /start
├── repositories/
│   ├── products.py      # общий upsert и чтение каталога
│   └── settings.py      # хранение выбранного chat_id
└── services/
    ├── catalog.py       # общая синхронизация любого provider
    └── test_chat.py     # правило «первый пользователь побеждает»
tests/
├── fixtures/            # сохранённые HTML-примеры, без живых запросов
└── test_*.py
```

Новые источники следует добавлять отдельными provider-модулями через тот же
`ParsedProduct`, `ProductRepository` и `CatalogService`.

## Фотографии и галереи

Mini App использует локальные WebP-превью и галереи с пролистыванием, увеличением
и избранным. Новые обложки автоматически попадают в очередь после импорта;
дополнительные фото и сломанные ссылки восстанавливаются фоновыми задачами.
Кэш ограничен `MEDIA_CACHE_MAX_MB` (по умолчанию 768 МБ), оригиналы не сохраняются.
Архитектура, ограничения диска, повторы и команды проверки описаны в
[MEDIA_PIPELINE.md](docs/MEDIA_PIPELINE.md).

Разметка и проверка фильтров: [FILTER_AUDIT.md](docs/FILTER_AUDIT.md).
Правило 60 дней и раздел с позициями за 1 ₽: [PUBLICATION_POLICY.md](docs/PUBLICATION_POLICY.md).
Сортировка всех моделей от новых к старым: [RECENCY_SORT.md](docs/RECENCY_SORT.md).

## Подписки

Добавлен доступ к каталогу: 7 дней бесплатно один раз, затем ручное продление на 30 дней через ЮKassa. Цена и включение — в админке, вкладка «Подписка». По умолчанию монетизация выключена.

Настройка магазина, ограничения перед рабочим запуском и проверки: [docs/SUBSCRIPTIONS.md](docs/SUBSCRIPTIONS.md).
Локальный модуль приёма платежей ЮKassa: [настройки, API и ограничения](docs/PAYMENTS.md).
По умолчанию выключен; доступ к каталогу остаётся прежним.
