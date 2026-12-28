#!/bin/sh
# Puts the system files of this version in place. Runs while the image is built and after every update.
set -e
S=/opt/shadow/current/sys
ln -sfn $S/shadow-ctl /usr/local/sbin/shadow-ctl
install -m 644 $S/shadow.service $S/shadow-ui.service $S/shadow-boot.service /etc/systemd/system/
install -m 644 $S/99-shadow.rules /etc/udev/rules.d/99-shadow.rules
install -m 440 $S/sudoers /etc/sudoers.d/shadow
install -m 644 $S/smb.conf /etc/samba/smb.conf
echo uinput > /etc/modules-load.d/shadow.conf
[ -d /run/systemd/system ] && systemctl daemon-reload
exit 0
