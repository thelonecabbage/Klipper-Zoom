#!/usr/bin/env bash
# Install the PTZ service on a systemd Klipper host.
# Local camera settings stay in the ignored config file; Moonraker receives a
# generated update-manager snippet that points to this Git checkout.
set -euo pipefail

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
config_file=${PTZ_CONFIG:-"$repo_dir/config.local.json"}
service_name=digital-ptz

if [[ ! -f "$config_file" ]]; then
    # First run creates an editable example and stops before installing anything.
    cp "$repo_dir/config.example.json" "$config_file"
    echo "Created $config_file. Edit source_url and camera settings, then rerun this installer."
    exit 0
fi

python3 -m venv "$repo_dir/.venv"
# Install dependencies and validate JSON before touching the system service.
"$repo_dir/.venv/bin/python" -m pip install -r "$repo_dir/requirements.txt"
"$repo_dir/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1]); from ptz_server import load_config; load_config(__import__("pathlib").Path(sys.argv[2]).resolve())' "$repo_dir" "$config_file"

unit_file=$(mktemp)
trap 'rm -f "$unit_file"' EXIT
# Run as the invoking user so its config and persisted views remain writable.
cat > "$unit_file" <<EOF
[Unit]
Description=Digital PTZ cropped camera feed
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$(id -un)
WorkingDirectory=$repo_dir
ExecStart="$repo_dir/.venv/bin/python" "$repo_dir/ptz_server.py" --config "$config_file"
Restart=on-failure
RestartSec=3
CPUQuota=100%
Nice=10

[Install]
WantedBy=multi-user.target
EOF
sudo install -m 644 "$unit_file" "/etc/systemd/system/$service_name.service"
sudo systemctl daemon-reload
sudo systemctl enable --now "$service_name.service"

origin=$(git -C "$repo_dir" remote get-url origin 2>/dev/null || true)
if [[ -n "$origin" ]]; then
    # Moonraker updates dependencies in the virtualenv and restarts this unit.
    cat > "$repo_dir/moonraker-update.conf" <<EOF
[update_manager $service_name]
type: git_repo
channel: dev
path: $repo_dir
origin: $origin
primary_branch: main
virtualenv: $repo_dir/.venv
requirements: requirements.txt
managed_services: $service_name
EOF
    echo "Add [include moonraker-update.conf] to moonraker.conf after copying $repo_dir/moonraker-update.conf to your printer config directory."
else
    echo "No Git origin found. Add one before configuring Moonraker updates."
fi
echo "Service: systemctl status $service_name; config: $config_file"
