# Базовая CRM на VPS с HTTPS

Для единого кабинета с интеграциями используйте [инструкцию для компании](SYNC020.md).

Запускать из каталога `deploy/` полной копии проекта. Нужны Docker Engine с Compose v2, домен с A и при наличии IPv6 корректной AAAA-записью, доступ снаружи к TCP 80/443 и исходящий HTTPS. UDP 443 используется для HTTP/3. PostgreSQL и API не публикуйте наружу. API доверяет заголовкам прокси в закрытой сети Compose, внешний трафик принимает только Caddy.

## Первый запуск

1. Выполнить `umask 077` и `cp env.example .env`. Указать CRM_DOMAIN без схемы и пути, ACME_EMAIL, VAPID_SUBJECT в формате mailto:адрес и два разных случайных пароля. Для каждого пароля можно выполнить `openssl rand -hex 32`. Ограничить права файла командой `chmod 600 .env`. Не сохранять его в Git.
2. Собрать образ. Для Web Push один раз добавить пару VAPID в закрытый файл. Если ключи уже есть, пропустить команду генерации. Без ключей работает только колокольчик.

```sh
docker compose config --quiet
docker compose build api
docker compose run --rm --no-deps -T api python scripts/generate_vapid.py >> .env
docker compose up -d --wait
docker compose exec api python scripts/bootstrap_director.py --login director@example.com
docker compose ps
```

3. Заменить логин директора своим и ввести пароль интерактивно при запуске bootstrap. Проверить `https://ваш-домен/health/ready` и вход с главной страницы. [Caddy](https://caddyserver.com/docs/automatic-https) получает и продлевает сертификат Let's Encrypt, сохраняйте том caddy_data. При ошибках смотреть `docker compose logs --tail=100 api caddy`. Для теста пушей понадобится подключённый клиентский Service Worker и зарегистрированная подписка. [Контракт PWA](../docs/api-contract.md#уведомления-и-web-push--миграция-007).

Образ копирует web/ при сборке. Новый фронтенд требует пересборки. Скрипт init-db.sh создаёт роль crm_app без прав суперпользователя только на новом томе. Смена переменной пароля не меняет существующую роль. API при запуске применяет миграции под транзакционной блокировкой и проверяет контрольные суммы. При обновлении сначала сделайте резервную копию, затем выполните `docker compose up -d --build --wait`. Для применения новых значений .env пересоздайте API. Не удаляйте том pgdata при обновлении.

## Бэкап и восстановление

Сначала вручную запустить `./backup_pg.sh`. Скрипт проверяет список объектов архива, затем публикует готовый файл и удаляет архивы своего формата возрастом от 14 суток. По умолчанию каталог — deploy/backups. Задать в crontab пользователя с доступом к Docker ежедневный запуск, заменив путь на фактический

```cron
15 3 * * * BACKUP_DIR=/srv/backups/almaly /srv/almaly-crm/deploy/backup_pg.sh
```

Архивы содержат данные CRM и секреты подписок. Ограничьте доступ и храните зашифрованную копию вне VPS. Отдельно сохраняйте .env с парой VAPID и файлы накладных. В дампе находятся только объекты PostgreSQL.

Проверять восстановление в отдельной пустой базе на сервере с созданной ролью crm_app. Не направлять работающий API на проверочную базу, чтобы не отправить сохранённые уведомления.

```sh
docker compose exec -T postgres createdb -U postgres almaly_restore
docker compose exec -T postgres pg_restore -U postgres -d almaly_restore --exit-on-error < /путь/к/архиву.dump
docker compose exec -T postgres psql -U postgres -d almaly_restore -c 'SELECT count(*) FROM public.schema_migrations'
```
