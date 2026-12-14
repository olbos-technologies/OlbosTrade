#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$EUID" == 0 ]]
out="$(realpath -m "$1")"
[[ ! -e "$out" ]]
mkdir -m 755 "$out"
root="$out/root"
here="$(cd "$(dirname "$0")" && pwd)"
debootstrap --variant=minbase --arch=amd64 noble "$root" http://archive.ubuntu.com/ubuntu/
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
unshare --mount --pid --fork --mount-proc bash -eu -c '
  mount --make-rprivate /
  mount -t proc proc "$1/proc"
  mount -t sysfs sysfs "$1/sys"
  mount --bind /dev "$1/dev"
  chroot "$1" apt-get update
  chroot "$1" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends linux-image-generic initramfs-tools systemd-sysv dbus python3 nftables iproute2
  umount "$1/dev" "$1/sys" "$1/proc"
' bash "$root"
rm -f "$root/usr/sbin/policy-rc.d"
install -d "$root/var/lib/ops46-reboot" "$root/usr/local/share" "$root/usr/local/lib/ops46" "$root/etc/systemd/system/multi-user.target.wants"
install -m 644 "$here/guest.py" "$root/usr/local/lib/ops46/guest.py"
install -m 600 "$here/policy.nft" "$root/var/lib/ops46-reboot/policy.nft"
sha256sum "$here/policy.nft" | cut -d ' ' -f1 > "$root/usr/local/share/ops46-policy.sha256"
echo 0 > "$root/var/lib/ops46-reboot/phase"
for unit in "$here"/*.service; do install -m 644 "$unit" "$root/etc/systemd/system/"; done
ln -s ../ops46-guest-driver.service "$root/etc/systemd/system/multi-user.target.wants/ops46-guest-driver.service"
ln -sf /dev/null "$root/etc/systemd/system/nftables.service"
printf '/dev/vda / ext4 defaults 0 1\n' > "$root/etc/fstab"
: > "$root/etc/machine-id"
kernel="$(find "$root/boot" -maxdepth 1 -name 'vmlinuz-*' | sort -V | tail -1)"
[[ -n "$kernel" ]]
version="$(basename "$kernel" | sed 's/^vmlinuz-//')"
test -s "$root/boot/initrd.img-$version"
cp "$kernel" "$out/vmlinuz"
cp "$root/boot/initrd.img-$version" "$out/initrd"
chroot "$root" dpkg-query -W > "$out/packages.txt"
truncate -s 4G "$out/guest.raw"
mke2fs -q -F -t ext4 -d "$root" "$out/guest.raw"
sha256sum "$out/vmlinuz" "$out/initrd" "$out/guest.raw" > "$out/fixture.sha256"
