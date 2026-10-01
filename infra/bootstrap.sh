#!/usr/bin/env bash
# Install the immutable, checksum-verified shadow release on the new EC2 worker.
set -euo pipefail
umask 077
archive_bucket=${1:?archive bucket required}
volume_id=${2:?new retained data volume required}
release_sha=${3:?release checksum required}
release_revision=${4:-799cc2ef21427d29e130ad8c57464f4d3aad62c2}
[[ $release_revision =~ ^[a-f0-9]{40}$ ]]
release_short=${release_revision:0:7}
export SUSQALI_RELEASE_REVISION="$release_revision"
[[ $archive_bucket =~ ^[a-z0-9-]{3,63}$ ]]
[[ $volume_id =~ ^vol-[a-f0-9]{17}$ ]]
[[ $release_sha =~ ^[a-f0-9]{64}$ ]]
[[ $(id -u) == 0 ]]
export AWS_REGION=us-east-2
export AWS_DEFAULT_REGION=us-east-2
export UV_PYTHON_INSTALL_DIR=/opt/susqali/python
export UV_CACHE_DIR=/var/cache/susqali-uv
release=/opt/susqali/releases/$release_short
mkdir -p /opt/susqali/releases /var/lib/susqali
serial=${volume_id//-/}
device=$(lsblk -dn -o NAME,SERIAL | awk -v serial="$serial" '$2 == serial {print "/dev/" $1}')
[[ $device =~ ^/dev/nvme[0-9]+n[0-9]+$ ]]
# Only the newly provisioned exact volume is eligible for initial formatting.
if ! blkid "$device" >/dev/null 2>&1; then
  mkfs.xfs "$device"
fi
filesystem=$(blkid -s TYPE -o value "$device")
[[ $filesystem == xfs ]]
uuid=$(blkid -s UUID -o value "$device")
if ! mountpoint -q /var/lib/susqali; then
  mount "$device" /var/lib/susqali
fi
[[ $(findmnt -no UUID /var/lib/susqali) == "$uuid" ]]
if ! awk '$2 == "/var/lib/susqali" {found=1} END {exit !found}' /etc/fstab; then
  printf 'UUID=%s /var/lib/susqali xfs defaults 0 2\n' "$uuid" >> /etc/fstab
fi
id susqali >/dev/null 2>&1 || useradd --system --home-dir /var/lib/susqali --shell /sbin/nologin susqali
chown susqali:susqali /var/lib/susqali
chmod 0700 /var/lib/susqali
chronyc waitsync 10 0.05
dnf install -y python3-pip tar gzip
python3 -m pip install --disable-pip-version-check uv==0.12.20
uv python install 3.13.15
aws s3 cp "s3://$archive_bucket/capture/releases/$release_short/release.tar.gz.hex" /var/tmp/susqali-release.tar.gz.hex --only-show-errors
# The MCP transport accepts text payloads; decode the explicitly encoded artifact.
python3 - <<'PY'
from pathlib import Path
encoded = Path('/var/tmp/susqali-release.tar.gz.hex').read_text()
assert len(encoded) <= 1_000_000
Path('/var/tmp/susqali-release.tar.gz').write_bytes(bytes.fromhex(encoded))
PY
printf '%s  /var/tmp/susqali-release.tar.gz\n' "$release_sha" | sha256sum -c -
# Immutable destinations avoid replacing a previous release in place.
mkdir "$release"
tar -xzf /var/tmp/susqali-release.tar.gz -C "$release" --no-same-owner
cd "$release"
python3 - <<'PY'
import hashlib
import json
import os
from pathlib import Path
manifest = json.loads(Path('manifest.json').read_text())
assert manifest['code_revision'] == os.environ['SUSQALI_RELEASE_REVISION']
assert manifest['mode'] == 'shadow'
for name, expected in manifest['sha256'].items():
    path = Path(name)
    assert not path.is_absolute() and '..' not in path.parts and path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
print('Release manifest verified')
PY
uv venv --python 3.13.15 "$release/.venv"
uv pip install --python "$release/.venv/bin/python" --require-hashes --no-deps -r runtime-requirements.txt
uv pip install --python "$release/.venv/bin/python" --no-deps susqali-0.1.0-py3-none-any.whl
# Public release files/interpreter must be readable by the unprivileged worker.
chmod -R a+rX /opt/susqali
BOT_MODE=shadow "$release/.venv/bin/susqali" check-config
"$release/.venv/bin/susqali" replay tests/fixtures/replay/foundation-v1.jsonl
# Finish any in-progress archive before switching both application and maintenance.
# Older releases may not yet have maintenance installed.
maintenance_enabled=false
resume_maintenance() {
  if $maintenance_enabled; then
    systemctl start susqali-maintenance.timer || true
  fi
}
maintenance_busy() {
  local service_state
  service_state=$(systemctl show susqali-maintenance.service --property=ActiveState --value)
  [[ $service_state != inactive && $service_state != failed ]]
}
trap resume_maintenance EXIT
if systemctl is-enabled susqali-maintenance.timer >/dev/null 2>&1; then
  maintenance_enabled=true
  systemctl stop susqali-maintenance.timer
  for attempt in {1..120}; do
    if ! maintenance_busy; then
      break
    fi
    sleep 2
  done
  if maintenance_busy; then
    systemctl start susqali-maintenance.timer
    printf 'Maintenance is still active; release switch refused\n' >&2
    exit 1
  fi
fi
if [[ -L /opt/susqali/current ]]; then
  ln -sfn "$(readlink /opt/susqali/current)" /opt/susqali/previous
fi
ln -s "$release" /opt/susqali/.current-new
mv -T /opt/susqali/.current-new /opt/susqali/current
install -m 0644 infra/susqali-capture.service /etc/systemd/system/susqali-capture.service
install -m 0644 infra/susqali-maintenance.service /etc/systemd/system/susqali-maintenance.service
install -m 0644 infra/susqali-maintenance.timer /etc/systemd/system/susqali-maintenance.timer
mkdir -p /etc/systemd/system/susqali-capture.service.d
printf '[Service]\nExecStartPre=/usr/bin/mountpoint -q /var/lib/susqali\n' > /etc/systemd/system/susqali-capture.service.d/mount.conf
systemctl daemon-reload
systemctl enable susqali-capture.service
systemctl restart susqali-capture.service
systemctl is-active susqali-capture.service
if $maintenance_enabled; then
  systemctl start susqali-maintenance.timer
fi
printf 'Shadow worker installed; live-order authority remains disabled\n'
