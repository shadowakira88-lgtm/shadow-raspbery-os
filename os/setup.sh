#!/bin/bash
# Runs inside the Raspberry Pi OS image (chroot): turns it into Shadow Pi OS.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
VERSION=$1
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod +x /usr/sbin/policy-rc.d   # start no services in here
apt-get update
apt-get install -y --no-install-recommends $(grep -v '^#' /tmp/build/os/packages.txt)

# the user everything runs as (Raspberry Pi OS ships a "pi" user without a password)
if id pi >/dev/null 2>&1; then
  usermod -l shadow -d /home/shadow -m pi; groupmod -n shadowpi pi   # Debian already has a "shadow" group, for /etc/shadow
else
  groupadd -g 1000 shadowpi; useradd -m -u 1000 -g shadowpi -s /bin/bash shadow
fi
[ "$(id -u shadow)" = 1000 ]
passwd -l shadow
usermod -aG video,render,input,audio,sudo,netdev shadow
rm -f /etc/sudoers.d/010_pi-nopasswd
install -d -o shadow -g shadowpi /home/shadow/Storage /home/shadow/Storage/{Downloads,Movies,Music,Photos,Documents}
install -d -m 700 -o shadow -g shadowpi /var/lib/shadow
install -d /media/shadow /opt/shadow/releases

cp -r /tmp/build/app /opt/shadow/releases/$VERSION
echo $VERSION > /opt/shadow/releases/$VERSION/VERSION
chown -R root:root /opt/shadow
ln -sfn /opt/shadow/releases/$VERSION /opt/shadow/current
/opt/shadow/current/sys/install.sh
install -D -m 755 /tmp/build/yt-dlp /usr/local/share/shadow/yt-dlp
visudo -c

# first start: no questions on the screen, no cloud set-up
echo shadow-pi > /etc/hostname
sed -i 's/^127\.0\.1\.1.*/127.0.1.1\tshadow-pi/' /etc/hosts; grep -q shadow-pi /etc/hosts || printf '127.0.1.1\tshadow-pi\n' >> /etc/hosts
[ -d /etc/cloud ] && touch /etc/cloud/cloud-init.disabled
systemctl disable userconfig.service 2>/dev/null || true
systemctl mask userconfig.service
rm -f /etc/systemd/system/getty@tty1.service.d/autologin.conf /etc/ssh/sshd_config.d/rename_user.conf
ln -sfn /usr/share/zoneinfo/Asia/Kuala_Lumpur /etc/localtime; echo Asia/Kuala_Lumpur > /etc/timezone
# Raspberry Pi OS ships with Wi-Fi off until a country is chosen; ours is set below
cat /var/lib/NetworkManager/NetworkManager.state || true
rm -f /var/lib/NetworkManager/NetworkManager.state
for f in /var/lib/systemd/rfkill/*; do [ -f "$f" ] && echo 0 > "$f"; done
systemctl enable shadow shadow-ui shadow-boot NetworkManager avahi-daemon systemd-timesyncd
# closed until switched on in Settings; the preset keeps the first start from turning them on again
OFF="ssh.service ssh.socket smbd.service nmbd.service samba-ad-dc.service winbind.service"
install -d /etc/systemd/system-preset
for u in $OFF; do
  echo "disable $u" >> /etc/systemd/system-preset/00-shadow.preset
  systemctl disable $u 2>/dev/null || true
done
systemctl disable getty@tty1 || true
systemctl set-default multi-user.target

# kinder to the SD card
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=32M\n' > /etc/systemd/journald.conf.d/shadow.conf

C=/boot/firmware/cmdline.txt
# console=tty1 must stay: the serial port is off on a Pi 4, and with no console at all the start ends in a kernel panic.
# The start text stays visible too, so a Pi that gets stuck shows where.
sed -i 's/ quiet//; s/ splash//; s/ plymouth[^ ]*//g' $C
sed -i '1 s/$/ consoleblank=0 cfg80211.ieee80211_regdom=MY/' $C
grep -q 'console=tty1' $C
[ "$(wc -l < $C)" -le 1 ]
cat > /boot/firmware/shadow-setup.txt <<'T'
# Only needed when the Pi has no screen and no LAN cable.
# Fill in, remove the # in front, save, then start the Pi.
# NAME=Shadow Pi NAS
# WIFI_NAME=
# WIFI_PASSWORD=
# WIFI_COUNTRY=MY
T
apt-get clean
rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d /etc/ssh/ssh_host_*
cat $C /boot/firmware/config.txt; df -h / /boot/firmware
