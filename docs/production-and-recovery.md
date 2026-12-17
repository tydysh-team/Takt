# Развёртывание и восстановление

## Профили

Development запускает `compose.yaml` и Vite. Для локальной демонстрации используется
`docker compose --profile mail up -d --wait`. Mailpit принимает почту внутри Compose
и показывает письма на loopback порту 8025. Development использует собственную БД.

Production использует `compose.production.yaml`, собранную SPA и HTTPS proxy.
Скопируйте `.env.production.example` в отдельный локальный `.env.production`.
Укажите действующий HTTPS origin, hostname, каталог с `tls.crt` и `tls.key`,
собственные уникальные ключи, отдельные пароли ролей БД и TLS SMTP.
Укажите SHA чистого checkout в TAKT_SOURCE_SHA. Для публичного HTTPS
используйте overlay внутреннего TLS по [профилю безопасности](security-release-profile.md).
Учётные данные хранилища и приложения создаются отдельно. Nginx
принимает HTTPS на контейнерном порту 8443.
Внутренние сервисы доступны из Docker-сетей проекта.

Проверьте конфигурацию и запустите зависимости.

```powershell
docker compose --env-file .env.production -p takt-release -f compose.production.yaml config --quiet
docker compose --env-file .env.production -p takt-release -f compose.production.yaml up -d --wait postgres rustfs
```

Создайте приватный bucket `takt-homework` операторской учётной записью RustFS. В доверенном
контуре с доступом к сервису настройте алиас `release` в официальном RustFS CLI. Примените
[политику приложения](../deploy/rustfs-app-policy.json) к отдельному IAM user.
При изменении имени bucket синхронно измените обе области политики. Секреты вводятся в
доверенной сессии из локального хранилища и не входят в отчёт или репозиторий.

```powershell
rc bucket create release/takt-homework
rc admin user add release $env:S3_ACCESS_KEY $env:S3_SECRET_KEY
rc admin policy create release takt-attachments deploy/rustfs-app-policy.json
rc admin policy attach release takt-attachments --user $env:S3_ACCESS_KEY
docker compose --env-file .env.production -p takt-release -f compose.production.yaml up -d --build --wait
```

Проверьте `GET /ready`, вход, прямой SPA-маршрут, выдачу защищённых cookie и реальный
upload/download. Отдельная задача migrate должна завершиться успешно перед запуском
worker. Compose запускает один Uvicorn worker. Развёртывание нескольких backend
реплик требует общего rate limiter и отдельного решения. Ограничения proxy и ASGI
объединяются с лимитами количества и размера вложений. [Порядок запуска Compose](https://docs.docker.com/compose/how-tos/startup-order/)

## Согласованная резервная копия

Запланируйте окно обслуживания. Остановите входящий трафик и прикладные фоновые
записи. Дождитесь завершения активных операций. Оператор должен держать PostgreSQL
и RustFS доступными для чтения и выполнять оба экспорта в одном окне.
Для контейнера проверки используйте отдельное имя проекта и разрешённые локальные данные.

1. Из снимка PostgreSQL сохраните `alembic_version`, количество профилей,
   учебных связей, уроков, заданий и вложений. Создайте `pg_dump -Fc`
   внутри контейнера PostgreSQL и скопируйте бинарный файл через `docker cp`.
   Это сохраняет байты на Windows PowerShell.
2. Запустите `python scripts/backup_storage.py export /backup/objects` в доверенном
   контейнере с тем же bucket и монтированным каталогом. Архив включает
   manifest.json, ключи, Content-Type и SHA-256 каждого объекта. Зафиксируйте
   SHA-256 дампа и манифеста через `Get-FileHash -Algorithm SHA256`.
3. Сохраните конфигурацию MFA и ключи `TOTP_ENCRYPTION_KEY` и
   `MFA_BACKUP_HMAC_KEY` в штатном защищённом хранилище выпуска.
   Без этих ключей восстановление MFA требует отдельного процесса.
4. Подготовьте папку с `postgres.dump`, `SHA256SUMS.txt` и `objects/manifest.json`.
   На доверенной машине с проверенным age выполните
   `python backend/scripts/backup_archive.py seal /protected/snapshot /separate/recipients.txt /vault/takt.age`.
   Передавайте в хранилище только шифротекст. Сохраните напечатанный SHA-256 отдельно
   в журнале с контролируемой записью. Приватный ключ age хранится в отдельном
   хранилище ключей. Рабочие plaintext-файлы размещайте на защищённом томе
   с ограниченным доступом и утверждённым сроком хранения.

## Восстановление и переключение

Получите доверенный SHA-256 и ключ из раздельных хранилищ. Подготовьте новый
каталог на защищённом томе.
`python backend/scripts/backup_archive.py unseal /vault/takt.age /separate/identity.txt /protected/restore --sha256 APPROVED_SHA256`.
Проверьте SHA-256 дампа по `SHA256SUMS.txt` и целостность объектов по manifest.

Создайте **новый** Compose project с отдельными volumes и другим loopback портом.
Сначала запустите только PostgreSQL и RustFS. Восстановите
`pg_restore --exit-on-error --no-owner --no-acl` в пустую БД. Проверьте Alembic,
подсчёты и выборочные связи. При необходимости поднимите миграции по инструкции
выбранного релиза. Подготовьте пустой bucket и отдельную прикладную учётную запись.

Пока ingress закрыт, примените [отзыв восстановленных credentials](../deploy/invalidate-restored-credentials.sql)
в новой БД через `psql -v ON_ERROR_STOP=1`. Обновите ключи JWT, refresh, административной
сессии и приглашений для восстановленного приложения. Сохраните ключи MFA, чтобы
сохранить действующий второй фактор и отметки об использованных recovery codes. Не активируйте токены и сессии из резервной копии.

Для копии объектов выполните `python scripts/backup_storage.py verify /backup/objects`,
затем `python scripts/backup_storage.py restore /backup/objects --target-bucket takt-homework`
с конфигурацией нового bucket. Restore проверяет контрольные суммы записанных объектов.
При повторе он принимает только уже существующие записи, соответствующие архиву.
Запустите backend и HTTPS proxy, проверьте профиль, вход с MFA, историю и загрузку
приложения. Проверьте, что прежние access/refresh/Admin сессии больше не действуют.

Ролевую модель и параметры public TLS задаёт [профиль безопасности выпуска](security-release-profile.md).

Для отката сначала закройте входящий трафик. Совместимый предыдущий образ
возвращается вместе с согласованной конфигурацией. При несовместимой схеме
восстановите проверенные парные снимки БД и bucket в новой инфраструктуре,
проверьте инварианты и переключите ingress. Рабочие volumes сохраняются.

## Reconciliation

В окне без записей запустите `python scripts/reconcile_homework_objects.py`.
Сопоставьте dry-run с метаданными, возрастом объектов и результатом backup.
Только после проверки оператор запускает `--delete` с адресной конфигурацией.
Один проход ограничен 1000 ключами на префикс и 100 удалениями. Сообщение о
следующих страницах означает неполное покрытие.

## QA БД и зависимости

Для pytest создайте выделенный PostgreSQL на loopback с БД `takt_test`. Укажите
одинаковые `DATABASE_URL` и `TEST_DATABASE_URL`, выставьте `APP_ENV=test`,
выполните `alembic upgrade head`, затем запустите pytest. Для повторного прогона
используйте свежий контейнер и отдельный loopback порт. Отдельная БД браузера
содержит синтетические данные для ручных проверок.

Backend Docker и CI используют `backend/constraints.txt`. Для установки в development
используйте `python -m pip install -c constraints.txt -e ".[dev]"` из `backend/`.
Там же актуализируется файл командой
`uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 --output-file constraints.txt --no-emit-index-url`.

У SMTP повторного запроса действует ограничение частоты. Приложение не гарантирует доставку
письма при временном отказе транспорта. При повторном запросе публичный ответ остаётся
нейтральным независимо от существования аккаунта.
