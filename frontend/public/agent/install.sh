#!/bin/sh
# CloudPulse agent installer for Linux servers (AWS EC2, Azure, Google Cloud, DigitalOcean, ...).
#
#   curl -fsSL https://<your-cloudpulse-site>/agent/install.sh | sudo sh -s -- --url https://<site> --token cpa_...
#
# What it does (read it before running it):
#   1. installs Python 3 and psutil with the system package manager (apt, dnf, yum or zypper),
#      falling back to pip into /opt/cloudpulse/lib if the distro has no psutil package;
#   2. downloads cloudpulse_agent.py from your CloudPulse site into /opt/cloudpulse/;
#   3. saves the URL and token in /etc/cloudpulse/agent.env (readable by root only);
#   4. sends one test report, then creates and starts the systemd service "cloudpulse-agent",
#      which keeps the agent running in the background and starts it again after a reboot.
#
# Remove everything again with:   curl -fsSL https://<site>/agent/install.sh | sudo sh -s -- --uninstall
set -eu

INSTALL_DIR=/opt/cloudpulse
CONF_DIR=/etc/cloudpulse
SERVICE=cloudpulse-agent
UNIT=/etc/systemd/system/$SERVICE.service
URL=""
TOKEN=""
ACTION=install

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="${2:-}"; shift 2 ;;
    --token) TOKEN="${2:-}"; shift 2 ;;
    --uninstall) ACTION=uninstall; shift ;;
    -h|--help) sed -n '2,15p' "$0" 2>/dev/null || true; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "run it as root, e.g. with: ... | sudo sh -s -- --url ... --token ..."
has_systemd() { [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; }

if [ "$ACTION" = uninstall ]; then
  if has_systemd && [ -f "$UNIT" ]; then
    systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
    rm -f "$UNIT"
    systemctl daemon-reload
  fi
  rm -rf "$INSTALL_DIR" "$CONF_DIR"
  say "CloudPulse agent removed. (Also remove the server on 'My servers' in CloudPulse.)"
  exit 0
fi

URL=$(printf '%s' "$URL" | sed 's:/*$::')
case "$URL" in
  http://?*|https://?*) ;;
  *) die "give your CloudPulse address with --url, e.g. --url https://cloudpulse.example.com" ;;
esac
case "$TOKEN" in
  cpa_?*) ;;
  *) die "give the server token from 'My servers' with --token (it starts with cpa_)" ;;
esac
case "$TOKEN" in
  *[!A-Za-z0-9_-]*) die "the token contains unexpected characters; copy it again from 'My servers'" ;;
esac

# ---------- 1. Python 3 + psutil ----------
have_psutil() { python3 -c 'import psutil' >/dev/null 2>&1; }
PYTHONPATH_LINE=""

say "Installing Python 3 and psutil"
if command -v apt-get >/dev/null 2>&1; then          # Ubuntu, Debian
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null
  apt-get install -y -qq python3 python3-psutil curl >/dev/null
elif command -v dnf >/dev/null 2>&1; then            # Amazon Linux 2023, Fedora, RHEL 8+, Rocky, Alma
  dnf install -y -q python3 python3-psutil >/dev/null 2>&1 || dnf install -y -q python3 >/dev/null
elif command -v yum >/dev/null 2>&1; then            # Amazon Linux 2, CentOS 7
  yum install -y -q python3 python3-psutil >/dev/null 2>&1 || yum install -y -q python3 >/dev/null
elif command -v zypper >/dev/null 2>&1; then         # openSUSE, SLES
  zypper -n -q install python3 python3-psutil >/dev/null
fi
command -v python3 >/dev/null 2>&1 || die "Python 3 is not installed and could not be installed automatically"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
  || die "Python 3.8 or newer is needed (found $(python3 -V 2>&1))"

if ! have_psutil; then
  # No distro package: install psutil with pip into our own folder (doesn't touch system Python).
  say "No psutil package for this system; installing it with pip into $INSTALL_DIR/lib"
  python3 -m pip --version >/dev/null 2>&1 || python3 -m ensurepip >/dev/null 2>&1 || true
  python3 -m pip install -q --target "$INSTALL_DIR/lib" psutil \
    || die "could not install psutil (install pip, gcc and python3-devel, then run this again)"
  PYTHONPATH_LINE="PYTHONPATH=$INSTALL_DIR/lib"
  PYTHONPATH="$INSTALL_DIR/lib" python3 -c 'import psutil' || die "psutil was installed but cannot be imported"
fi

# ---------- 2. the agent ----------
say "Downloading the agent from $URL"
mkdir -p "$INSTALL_DIR" "$CONF_DIR"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$URL/agent/cloudpulse_agent.py" -o "$INSTALL_DIR/cloudpulse_agent.py.new"
elif command -v wget >/dev/null 2>&1; then
  wget -q "$URL/agent/cloudpulse_agent.py" -O "$INSTALL_DIR/cloudpulse_agent.py.new"
else
  die "curl or wget is needed to download the agent"
fi
grep -q "CloudPulse agent" "$INSTALL_DIR/cloudpulse_agent.py.new" \
  || die "$URL/agent/cloudpulse_agent.py is not the CloudPulse agent; check the --url"
mv "$INSTALL_DIR/cloudpulse_agent.py.new" "$INSTALL_DIR/cloudpulse_agent.py"
chmod 644 "$INSTALL_DIR/cloudpulse_agent.py"

# ---------- 3. settings (token stays out of the process list and the unit file) ----------
umask 077
{
  echo "CLOUDPULSE_URL=$URL"
  echo "CLOUDPULSE_TOKEN=$TOKEN"
  [ -n "$PYTHONPATH_LINE" ] && echo "$PYTHONPATH_LINE"
  echo "PYTHONUNBUFFERED=1"
} > "$CONF_DIR/agent.env"
umask 022

# ---------- 4. test, then run as a service ----------
say "Sending a test report"
( set -a; . "$CONF_DIR/agent.env"; set +a; python3 "$INSTALL_DIR/cloudpulse_agent.py" --once ) \
  || die "the test report failed (see the message above). Nothing is running yet."

if ! has_systemd; then
  say "Installed, but this system has no systemd, so it can't run as a service."
  echo "Start it in the background with:"
  echo "  sh -c 'set -a; . $CONF_DIR/agent.env; exec python3 $INSTALL_DIR/cloudpulse_agent.py' >> /var/log/cloudpulse-agent.log 2>&1 &"
  exit 0
fi

cat > "$UNIT" <<EOF
[Unit]
Description=CloudPulse monitoring agent (sends CPU, memory, disk and network to $URL)
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=$CONF_DIR/agent.env
ExecStart=/usr/bin/env python3 $INSTALL_DIR/cloudpulse_agent.py
Restart=on-failure
RestartSec=30
# exit code 2 = the token was rejected: don't keep retrying with a revoked token
RestartPreventExitStatus=2
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable -q "$SERVICE"
sleep 5   # CloudPulse accepts one report per server every 5 s; the test report was just sent
systemctl restart "$SERVICE"
sleep 2
if systemctl is-active -q "$SERVICE"; then
  say "Done. The CloudPulse agent is running and starts automatically after a reboot."
  echo "  Status:    systemctl status $SERVICE"
  echo "  Logs:      journalctl -u $SERVICE -f"
  echo "  Uninstall: curl -fsSL $URL/agent/install.sh | sudo sh -s -- --uninstall"
else
  journalctl -u "$SERVICE" -n 20 --no-pager || true
  die "the service did not start; see the log above"
fi
