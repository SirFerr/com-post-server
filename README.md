# Community Compost backend

Локальный шлюз слушает `http://localhost:8000`: JSON API и Swagger (`/docs`) идут в `api`, панель (`/web`) и её статика (`/static`) — в `web`. ML-инференс и обучение запускаются отдельными сервисами. Границы и общие зависимости описаны в [docs/architecture.md](docs/architecture.md).

При обновлении существующей базы после запуска новых сервисов выполните `docker compose exec api python -m tools.backfill_telemetry`: команда идемпотентно ставит старые записи телеметрии в очередь доставки. Для production используйте `docker compose --env-file .env.production -f docker-compose.prod.yml exec api python -m tools.backfill_telemetry`.

Архитектурные границы и правила модулей: [docs/architecture.md](docs/architecture.md).
Результаты проверки сервера и решение по микросервисам: [docs/server-review.md](docs/server-review.md).

Основной API проверен с Python 3.12 и 3.14; полный набор зависимостей для разработки и ML зафиксирован для Python 3.12. Для воспроизводимого запуска тестов используйте Python 3.12 и `pip install -r requirements-dev.txt`, затем `pytest -q`. Проверка PostgreSQL принимает `TEST_DATABASE_URL` (только для тестовой базы); CI прогоняет оба варианта.

FastAPI-сервер выпускного проекта: авторизация, карта/QR, одноразовые BLE-команды, фото, baseline-классификатор, модерация, полноценный административный API, телеметрия, аудит, баллы, нарушения и блокировка после трёх нарушений.

Регистрация проверяет email, имя и сложность пароля. JWT содержит `iat`/`exp`; API различает просроченный и повреждённый токен. Обычный перезапуск API не сбрасывает сессии, если `JWT_SECRET` и PostgreSQL сохранены.

Связанные компоненты: [Android-приложение](https://github.com/SirFerr/com-post-android-app) · [прошивка ESP32](https://github.com/SirFerr/com-post-iot).

## Локальный запуск

```bash
docker compose up -d --build
docker compose exec -e BOOTSTRAP_ADMIN_EMAIL -e BOOTSTRAP_ADMIN_PASSWORD api python -m app.seed
```

Локальный стек включает PostgreSQL, два S3-хранилища RustFS, API, веб-панель, ML,
телеметрию и мониторинг. Compose применяет миграции и создаёт S3-бакеты перед
запуском API. Данные RustFS сохраняются в томах `photo-s3-data` и `firmware-s3-data`.

- API и Swagger — [localhost:8000/docs](http://localhost:8000/docs)
- Основная панель — [localhost:8000/web](http://localhost:8000/web)
- Правила закладки — [localhost:8000/web/rules](http://localhost:8000/web/rules)
- Инструкция модератора — [localhost:8000/web/moderation/guide](http://localhost:8000/web/moderation/guide)
- Управление учётными записями — [localhost:8400/web/users](http://localhost:8400/web/users)
- ML-админка — [localhost:8300/web/ml](http://localhost:8300/web/ml)
- Консоль хранилища фото — [localhost:9001](http://localhost:9001)
- Grafana — [localhost:3000](http://localhost:3000)

Веб-панель разделяет возможности по ролям: модерация фотографий, оборудование и телеметрия для инженера, пользователи/роли/блокировки и аудит для администратора. При добавлении базовой ESP32 сервер сам создаёт секрет, Android передаёт его устройству по BLE, а интерфейс никогда его не показывает.

Перед seed экспортируйте `BOOTSTRAP_ADMIN_EMAIL` и `BOOTSTRAP_ADMIN_PASSWORD` (не короче 12 символов). Пользователи регистрируются самостоятельно, а роли модератора и инженера назначает администратор. Роль администратора выдаётся только через веб-панель.

Регистрация требует пароль от 8 символов с заглавной и строчной буквами и цифрой; специальный символ не требуется. Изменение пользователей и оборудования требует повторного ввода пароля действующего администратора.

Локальные порты привязаны к loopback. Для теста с физического телефона задайте
`COMPOST_BIND_ADDRESS` равным LAN-адресу компьютера и `S3_PUBLIC_ENDPOINT` равным
`http://LAN-адрес:9000`. Корневой адрес `:8000/` перенаправляет в веб-панель.

Учётные записи и роли администратор настраивает на отдельном порту `8400`.
На удалённом сервере используйте SSH-туннель `ssh -N -L 8400:127.0.0.1:8400 user@compost-host`.
Обычных пользователей можно блокировать и разблокировать в основной панели. Сотрудниками управляют из панели учётных записей.
В панели учётных записей администратор может создать сотрудника, указав почту, роль и начальный пароль.
Сотрудник может изменить собственный пароль через меню аккаунта в основной панели.
Правила приёма отходов, подача апелляции и повторная проверка описаны в [docs/deposit-rules.md](docs/deposit-rules.md).

Без Docker: `python -m venv .venv`, установить `requirements.txt`, затем `python -m app.seed` и `uvicorn app.main:app --reload`. Тесты: `pytest -q`.

Переменные: `DATABASE_URL`, `JWT_SECRET`, `JWT_TTL_MINUTES`, `WEB_SESSION_TTL_DAYS`, `COMMAND_TTL_SECONDS`, `S3_ENDPOINT`, `S3_PUBLIC_ENDPOINT`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET`, `ML_SERVICE_URL`. Веб-авторизация хранится в защищённой `HttpOnly` cookie в течение 30 дней по умолчанию; срок настраивается через `WEB_SESSION_TTL_DAYS`.

ML-контейнер загружает фото из MinIO и применяет прозрачную эвристику цветовых областей (`LIKELY_VALID`, `LIKELY_INVALID`, `NEEDS_MANUAL_REVIEW`). Решение не заменяет модератора и подготовлено так, чтобы позже заменить реализацию `/analyze` обученной моделью без изменений Android и бизнес-процесса.

Отдельная [ML-админка](http://localhost:8300/web/ml) использует учётные записи администраторов ComPost. Порядок отбора фотографий, версионирования датасета, запуска обучения и публикации модели описан в [`docs/ml-operations.md`](docs/ml-operations.md).

Готовая конфигурация для развёртывания на Linux-сервере с HTTPS, PostgreSQL, двумя S3-хранилищами, ML-сервисом, постоянным обработчиком обучения и резервным копированием описана в [`docs/deployment.md`](docs/deployment.md).

Архитектура и ограничения описаны в каталоге `docs`. Для демонстрации: запустить Compose, выполнить seed, войти пользователем, выбрать ближайший компостер, пройти OPEN, загрузить фото, выполнить CLOSE, затем отклонить проверку модератором.
