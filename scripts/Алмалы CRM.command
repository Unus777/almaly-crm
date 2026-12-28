#!/bin/zsh
# Отдельная локальная база 020. Запуск из Finder.
set -eu
cd "${0:A:h:h}"
export PATH="/opt/homebrew/opt/postgresql@16/bin:/usr/local/opt/postgresql@16/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
url='http://127.0.0.1:8820/'
crm020_ready() {
  /usr/bin/curl --noproxy '*' -fs --max-time 2 "${url}health/ready" >/dev/null &&
  /usr/bin/curl --noproxy '*' -fs --max-time 2 "$url" |
    /usr/bin/grep -q 'data-training="0"'
}
if crm020_ready; then
  /usr/bin/open "$url"
  exit 0
fi
if /usr/bin/nc -z -G 1 127.0.0.1 8820; then
  echo "Порт 8820 занят. Проверьте уже открытое окно CRM."
  exit 1
fi
echo "Алмалы CRM · $url"
echo "Оставьте окно открытым во время работы. Остановка — Ctrl+C."
(
  for i in {1..60}; do
    if crm020_ready; then
      /usr/bin/open "$url"
      exit 0
    fi
    /bin/sleep 0.5
  done
) &
exec .venv/bin/python -m scripts.company020
