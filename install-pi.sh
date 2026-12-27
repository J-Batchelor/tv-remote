#!/usr/bin/env bash
# One-command install on Raspberry Pi OS (Bookworm/Trixie, 64-bit).
# Run from the extracted tv-remote folder:  ./install-pi.sh
# Add --tailscale to also install Tailscale (for use away from home).
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
USER_NAME="${SUDO_USER:-$USER}"

echo "==> Installing system packages (python3-venv)…"
if ! python3 -c 'import venv' 2>/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq python3-venv python3-pip
fi

echo "==> Creating virtualenv and installing dependencies…"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

[ -f config.json ] || cp config.example.json config.json
mkdir -p data
chmod 700 data

echo "==> Installing systemd service (auto-start on boot)…"
sudo tee /etc/systemd/system/tv-remote.service > /dev/null <<EOF
[Unit]
Description=TV Remote bridge (onn + Samsung Frame + LG)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python bridge.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now tv-remote.service
sleep 2

IP="$(hostname -I | awk '{print $1}')"
echo
echo "==> Service status:"
systemctl --no-pager --lines=3 status tv-remote.service || true
echo
echo "==> Looking for your TVs on the network…"
.venv/bin/python discover.py || true
echo
echo "Done. Open the remote on your phone:"
echo "    http://$IP:8787        (or http://$(hostname).local:8787)"
echo "Then, per TV: enter its IP in the Setup panel, tap Pair, accept on the TV."
echo "Logs:  journalctl -u tv-remote -f"

if [ "${1:-}" = "--tailscale" ]; then
  echo
  echo "==> Installing Tailscale…"
  curl -fsSL https://tailscale.com/install.sh | sh
  echo "Now run:  sudo tailscale up"
  echo "Then:     sudo tailscale serve --bg 8787"
  echo "That makes the remote reachable from anywhere on your tailnet"
  echo "and lets an assistant control the TVs through the same API."
fi
