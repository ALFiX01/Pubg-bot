# PUBG Discord Bot

Отдельный Discord-бот для PUBG Center.

## Что умеет

- `/pubg` - открывает панель управления PUBG Center в ЛС.
- В панели можно проверить игрока, открыть статистику, управлять слежкой и сохранить свой PUBG профиль без дополнительных slash-команд.
- Сохранённый профиль даёт быстрые кнопки: мой статус, моя статистика, Отслеживать меня.
- Быстрые slash-команды: `/pubgcheck ник`, `/pubgstats ник`, `/pubgwatch ник`.
- `/pubgprofile действие [ник]` - единая команда профиля: `показать`, `сохранить`, `удалить`.
- Главное меню: проверка игрока, статистика через официальный PUBG API, профиль и меню отслеживания.
- Меню отслеживания: добавить игрока, посмотреть список, открыть детали игрока, обновить статусы, удалить игрока.
- Кнопка "Сообщить если забанят" оформляет длинную подписку на игрока, который сейчас не забанен.
- Умное отслеживание может само добавить подозрительных игроков из последних убийц сохранённого профиля.
- Фоновая проверка сохранённых профилей присылает ЛС, если среди недавних убийц найден игрок с высокой античит-оценкой.
- Для параметра `ник` в быстрых командах работает автодополнение из профиля, watchlist и недавних убийц.
- Все пользовательские ники проходят единую валидацию: бот не отправляет в API пробелы, ссылки, Discord-упоминания и небезопасные символы.
- Для сбора статистики бот использует только официальный PUBG API (`PUBG_API_KEY`): lifetime/ranked/survival mastery, последние матчи, карты, оружие и тиммейты по match details + telemetry. Внешняя ссылка профиля в карточках не используется как источник статистики.

Watchlist хранится в `data/pubg_watchlist.json`.
Сохранённые пользовательские ники хранятся в `data/pubg_profiles.json`.
Уже отправленные предупреждения о подозрительных убийцах хранятся в `data/pubg_suspicious_alerts.json`.

## Структура кода

- `bot.py` - запуск Discord-бота, синхронизация slash-команд и lifecycle.
- `pubg_watcher.py` - совместимый импорт старого модуля.
- `watcher.py` - orchestration, фоновые задачи и бизнес-сценарии.
- `views.py` / `modals.py` - Discord UI.
- `storage.py` - чтение и запись watchlist/profiles.
- `models.py` - типы, enum статусов и datetime helpers.
- `player_names.py` - нормализация и валидация PUBG ников перед API-запросами.
- `constants.py` - настройки, лимиты, пути к assets и словари PUBG.
- `cache.py` - общие TTL/cache helpers.
- `pubg_api.py` - HTTP/PUBG API helpers.
- `embeds.py` - общие helpers для статусов в embed'ах.

## Переменные окружения

Обязательная:

```bash
PUBG_DISCORD_TOKEN=токен_нового_discord_бота
```

Опциональные:

```bash
PUBG_TARGET_GUILD_ID=977221768571940944
PUBG_LOG_CHANNEL_ID=1505314657173373039
PUBG_COMMAND_SYNC=guild
PUBG_API_KEY=ключ_официального_PUBG_API
```

Если `PUBG_DISCORD_TOKEN` не задан, бот попробует использовать `DISCORD_TOKEN`.
Пример локального env-файла есть в `.env.example`.

## Настройка Discord-бота

1. Создай нового бота в Discord Developer Portal.
2. В OAuth2 включи scopes:
   - `bot`
   - `applications.commands`
3. Пригласи бота на сервер с правами:
   - `Send Messages`
   - `Read Message History`
   - `Embed Links`
   - `Attach Files`
   - `Use External Emojis` не обязателен.
4. Для использования `/pubg` прямо в ЛС у приложения должна быть доступна установка/использование в приватном контексте. В Discord команда регистрируется как `/pubg`: slash-команды не поддерживают заглавные буквы в названии.
5. `Message Content Intent` больше не нужен: бот не читает prefix-команды.
6. Убедись, что бот видит канал логов из `PUBG_LOG_CHANNEL_ID`.

## Развертывание на Ubuntu VPS

Ниже пример для каталога `/opt/pubg_bot`.

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip

sudo mkdir -p /opt/pubg_bot
sudo chown -R "$USER":"$USER" /opt/pubg_bot
```

Загрузи содержимое папки `Pubg_bot` на сервер в `/opt/pubg_bot`, затем:

```bash
cd /opt/pubg_bot
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

Создай env-файл:

```bash
sudo nano /etc/pubg-bot.env
```

Содержимое:

```ini
PUBG_DISCORD_TOKEN=токен_нового_discord_бота
PUBG_TARGET_GUILD_ID=977221768571940944
PUBG_LOG_CHANNEL_ID=1505314657173373039
PUBG_API_KEY=ключ_официального_PUBG_API
```

Права:

```bash
sudo chmod 600 /etc/pubg-bot.env
```

Проверочный ручной запуск:

```bash
cd /opt/pubg_bot
set -a
source /etc/pubg-bot.env
set +a
.venv/bin/python bot.py
```

Если бот запустился, останови его `Ctrl+C` и создай systemd-сервис:

```bash
sudo nano /etc/systemd/system/pubg-bot.service
```

Содержимое:

```ini
[Unit]
Description=PUBG Discord Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/pubg_bot
EnvironmentFile=/etc/pubg-bot.env
ExecStart=/opt/pubg_bot/.venv/bin/python /opt/pubg_bot/bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Запуск:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now pubg-bot
sudo systemctl status pubg-bot
```

Логи:

```bash
journalctl -u pubg-bot -f
```

Обновление кода:

```bash
cd /opt/pubg_bot
source .venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart pubg-bot
```
