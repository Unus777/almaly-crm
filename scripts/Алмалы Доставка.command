#!/bin/zsh
# Локальный учебный режим. Запуск двойным щелчком из Finder.
set -eu
cd "${0:A:h:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
url='http://127.0.0.1:8801/'
company_ready() {
  /usr/bin/curl --noproxy '*' -fsS --max-time 2 "${url}training/profiles" 2>/dev/null |
    /usr/bin/grep -q '"director"'
}
if company_ready; then
  /usr/bin/open "$url"
  exit 0
fi
if /usr/bin/nc -z -G 1 127.0.0.1 8801; then
  echo "Порт 8801 уже занят другой программой. Она продолжает работать."
  exit 1
fi
echo "Алмалы Доставка · Учебная база"
echo "Оставьте окно открытым во время работы. Остановка — Ctrl+C."
(
  for i in {1..60}; do
    if company_ready; then
      /usr/bin/open "$url"
      exit 0
    fi
    /bin/sleep 0.5
  done
) &
exec .venv/bin/python -m scripts.company --training
