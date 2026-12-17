#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(id -u)" != 0 ]]; then echo 'Запустите sudo bash install.sh'; exit 1; fi
if [[ ! -d /run/systemd/system ]]; then echo 'Требуется Linux с systemd.'; exit 1; fi
/usr/bin/python3 -c 'import sys,sqlite3,zoneinfo; assert sys.version_info >= (3,10); zoneinfo.ZoneInfo("Asia/Yekaterinburg")' || { echo 'Установите Python 3.10+ и tzdata.'; exit 1; }
/usr/bin/python3 -B -m unittest -q test_bot
envfile=/etc/vk-class-planner.env
umask 077
if [[ ! -s "$envfile" || "${1:-}" == "--new-key" ]]; then
    read -rp 'Числовой ID сообщества без минуса: ' group
    [[ "$group" =~ ^[1-9][0-9]*$ ]] || { echo 'Проверьте ID'; exit 1; }
    read -rsp 'Вставьте ключ сообщества (ввод скрыт) и нажмите Enter: ' token
    echo
    [[ "$token" =~ ^[A-Za-z0-9._+/=-]+$ ]] || { echo 'Проверьте ключ'; exit 1; }
    VK_GROUP_ID="$group" VK_TOKEN="$token" /usr/bin/python3 -B bot.py --check
    tmp=$(mktemp /etc/vk-class-planner.env.XXXXXX)
    printf 'VK_GROUP_ID=%s\nVK_TOKEN=%s\n' "$group" "$token" >"$tmp"
    mv "$tmp" "$envfile"
    unset token
fi
install -d -m 755 /opt/vk-class-planner
install -m 644 planner.py bot.py /opt/vk-class-planner/
install -m 644 planner.service /etc/systemd/system/vk-class-planner.service
systemctl daemon-reload
systemctl enable vk-class-planner.service
systemctl restart vk-class-planner.service
sleep 2
systemctl is-active vk-class-planner.service
echo 'Проверьте «Начать» в личных сообщениях сообщества VK.'
