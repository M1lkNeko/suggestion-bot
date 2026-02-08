# Suggestionbot (Telegram предложка)

Телеграм-бот на **aiogram v3** для приёма предложений (текст/медиа), отправки на модерацию админам и публикации в канал.
Хранилище — SQLite.

Пример бота - @SuggestionKotelnichbot

## Возможности
- Проверка подписки пользователя на канал
- (Опционально) верификация по номеру телефона (VP)
- Приём текста и медиа/альбомов
- Отправка предложений всем админам с кнопками: Одобрить / Отклонить / Бан автора / Карточка
- Публикация в канал + ссылка на обсуждение (комментарии)
- Экспорт CSV: users / bans / suggestions / publications
- Авто-очистка служебных сообщений у админов после решения

## Быстрый старт (локально)

### 1) Установка
```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/Mac:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2) Настройка переменных окружения
Скопируй пример:
```bash
cp .env.example .env
```
Заполни значения в `.env`.

### 3) Запуск
```bash
python bot.py
```

## Запуск на сервере (systemd)

1) Склонируй репозиторий на сервер:
```bash
git clone <YOUR_REPO_URL>
cd suggestion-bot-github
```

2) Создай виртуальное окружение и установи зависимости:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3) Создай `.env` (по образцу `.env.example`) и запусти:
```bash
python bot.py
```

### systemd unit (пример)
Создай файл `/etc/systemd/system/suggestion-bot.service`:

```ini
[Unit]
Description=Telegram Suggestion Bot
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/suggestion-bot
EnvironmentFile=/opt/suggestion-bot/.env
ExecStart=/opt/suggestion-bot/.venv/bin/python /opt/suggestion-bot/bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Далее:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now suggestion-bot
sudo systemctl status suggestion-bot
sudo journalctl -u suggestion-bot -f
```
