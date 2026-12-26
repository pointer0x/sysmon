# sysmon

Монитор системных ресурсов, построенный **только на парсинге `/proc`** — без
psutil, без `vmstat`/`iostat`, без обращений к `/sys`. Пишет на Python (uv),
HTTP API на FastAPI.

## Что умеет

| Источник `/proc` | Что отдаём |
|---|---|
| `/proc/stat` | загрузка CPU (суммарно и по ядрам, %), `procs_running`, `procs_blocked` |
| `/proc/cpuinfo` | модель CPU, vendor, физические/логические ядра, частота |
| `/proc/meminfo` | память: total/used/free/available, buffers, cached, swap |
| `/proc/diskstats` | активность блочных устройств (чтения/записи, сектора, ms, очередь) |
| `/proc/net/dev` | сетевой трафик по интерфейсам |
| `/proc/loadavg` | нагрузка 1/5/15 мин, running/total процессов |
| `/proc/uptime` | аптайм |

Данные **cumulative** (с boot). В фоне работает сэмплер (asyncio-задача в lifespan),
который каждую секунду читает CPU и сеть и считает дельту между двумя срезами.
Эндпоинты только отдают последний результат и сами замеров не делают. На первом
замере `usage_percent` и `*_bytes_per_sec` возвращаются как `null` — нужно хотя бы
два среза.

> Почему нет процента занятого места на дисках: `/proc` не несёт информации о
> свободном пространстве файловой системы. Доступна активность дисков
> (счётчики чтения/записи), но не `df`.

## Запуск локально (uv)

```bash
uv sync
uv run sysmon
# или напрямую:
# uv run uvicorn sysmon.api:app --host 0.0.0.0 --port 8000
```

API: `http://<host>:8000/docs` (Swagger UI), эндпоинты:

- `GET /api/v1/overview` — всё сразу
- `GET /api/v1/cpu`
- `GET /api/v1/memory`
- `GET /api/v1/disks`
- `GET /api/v1/network`
- `GET /api/v1/system`
- `GET /api/v1/docker` — контейнеры Docker (см. «Docker monitoring»)
- `GET /health` — проверка, что `/proc` доступен (503, если нет)

Переменные окружения:

- `SYSMON_PROC_ROOT` — путь к `/proc` (по умолчанию `/proc`)
- `HOST`, `PORT` — интерфейс/порт для `uv run sysmon` (по умолчанию `0.0.0.0:8000`)
- `SYSMON_RELOAD=1` — режим reload uvicorn для разработки
- `DOCKER_HOST` — адрес docker-socket-proxy (по умолчанию `http://127.0.0.1:2375`);
  поддерживаются только `tcp://`/`http://` значения
- `SYSMON_DOCKER_PROXY_URL` — запасной вариант адреса прокси, если `DOCKER_HOST` не задан

## Тесты

```bash
uv run pytest
```

## Docker

Сборка и запуск:

```bash
docker compose up --build
```

В `docker-compose.yml` хост-каталог `/proc` монтируется в контейнер в режиме
`:ro`, а контейнер делит с хостом сетевые и PID-неймспейсы (`network_mode: host`
и `pid: host`) — поэтому монитор показывает **ресурсы хоста**, а не контейнера:
CPU, память, диски, интерфейсы сети, нагрузку, аптайм. `ports:` при этом не нужен:
приложение слушает хост-порт `8000` напрямую.

## Docker monitoring

Раздел `/api/v1/docker` отдаёт список контейнеров хоста (имя, образ, статус,
аптайм running-контейнеров, проброшенные порты, restart count, метки).

`/var/run/docker.sock` в sysmon **не монтируется**. Вместо этого в compose
поднят `docker-socket-proxy` (Tecnativa): сокет смонтирован только в него, а
прокси даёт только чтение — `CONTAINERS=1`, `POST=0`. Sysmon обращается к
прокси по `http://127.0.0.1:2375` через httpx; порт прокси опубликован на
loopback (`127.0.0.1:2375:2375`), доступный sysmon'у через `network_mode: host`.

Ошибки прокси (недоступен, 5xx) не роняют API: эндпоинт отвечает
`available: false` + `error`, остальные разделы продолжают работать.

Без прокси локально раздел просто сообщит, что прокси недоступен — можно
поднять его вручную:

```bash
docker run -d --name docker-socket-proxy \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -e CONTAINERS=1 -e POST=0 \
  -p 127.0.0.1:2375:2375 \
  docker.io/tecnativa/docker-socket-proxy:latest
```

Сборка вручную:

```bash
docker build -t sysmon .
docker run --rm --pid=host --network=host -v /proc:/proc:ro sysmon
```

## Структура проекта

```
src/sysmon/
├── parsers.py         # чистые парсеры файлов /proc (без состояния)
├── collectors.py      # фоновый сэмплер: последний снапшот CPU/сети, остальное live
├── docker_monitor.py  # список контейнеров через docker-socket-proxy (httpx)
├── models.py          # pydantic-схемы ответов
├── api.py             # FastAPI-приложение
├── cli.py             # запуск с помощью uvicorn
├── utils.py           # общие утилиты (utcnow, format_uptime)
└── __main__.py
tests/              # pytest: парсеры + интеграция API на фиктивных /proc
                  # + docker-раздел с мок-прокси
```
