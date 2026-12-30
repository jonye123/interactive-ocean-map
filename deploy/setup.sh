#!/usr/bin/env bash
# Sets up the map on the server, or updates it. Safe to run again at any time.
#
#   deploy/setup.sh 203.0.113.7        first time: the server's IPv4 address, or your domain name
#   deploy/setup.sh                    after "git pull": rebuild and restart what changed
#   deploy/setup.sh map.example.com    switch to a new address later
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$PWD" != /opt/ocean-map ]; then
  echo "The nightly job expects the code in /opt/ocean-map, but this is $PWD" >&2; exit 1
fi

if [ -f .env ]; then
  if [ $# -gt 0 ]; then sed -i "s|^SITE_ADDRESS=.*|SITE_ADDRESS=$1|" .env; fi
else
  address=${1:?give the server\'s IP address or your domain name, e.g. deploy/setup.sh 203.0.113.7}
  # The password is made here and never leaves the server. Hex, so it needs no escaping in a URL.
  # Postgres only reads it when the database is first created, so don't edit it afterwards.
  (umask 077; cat > .env <<ENV
COMPOSE_FILE=compose.prod.yml
SITE_ADDRESS=$address
POSTGRES_PASSWORD=$(openssl rand -hex 24)
ENV
  )
fi

docker compose --profile jobs build
docker compose up -d --wait
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile   # picks up Caddyfile edits
docker image prune -f >/dev/null                                          # drops the replaced builds

cp deploy/ocean-map-nightly.{service,timer} /etc/systemd/system/
# Security updates install themselves on Ubuntu. Some need a reboot: do that at a quiet hour.
echo 'Unattended-Upgrade::Automatic-Reboot "true"; Unattended-Upgrade::Automatic-Reboot-Time "05:30";' \
  > /etc/apt/apt.conf.d/60ocean-map-reboot
systemctl daemon-reload
systemctl enable --now ocean-map-nightly.timer

echo
echo "Running at https://$(sed -n 's/^SITE_ADDRESS=//p' .env)"
echo "The certificate can take a minute the first time."
