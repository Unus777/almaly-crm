#!/bin/zsh
set -eu
cd "${0:A:h:h}"
url=http://127.0.0.1:8818/
entry="$PWD/.local/company-read/Открыть заказы.html"
viewer_ready() {
  /usr/bin/curl --noproxy '*' -fsS --max-time 2 "$url" 2>/dev/null |
    /usr/bin/grep -q 'data-orders-readonly'
}
if viewer_ready; then
  /usr/bin/open "$entry"
  exit 0
fi
if /usr/bin/nc -z -G 1 127.0.0.1 8818; then
  echo "Порт 8818 занят. Запущенная программа продолжает работать."
  exit 1
fi
echo "Алмалы Доставка · Рабочие заказы только для чтения"
echo "Оставьте окно открытым во время просмотра. Остановка — Ctrl+C."
(
  for i in {1..40}; do
    if viewer_ready; then
      /usr/bin/open "$entry"
      exit 0
    fi
    /bin/sleep 0.5
  done
) &
exec .venv/bin/python -m scripts.company_read
