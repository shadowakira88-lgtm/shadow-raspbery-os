# Shadow Pi OS

An operating system for the **Raspberry Pi 4 Model B** that starts straight into **Shadow Explorer**: a NAS, a download
server and a TV player that pairs with the Shadow Explorer app on Android and Windows.

It is Raspberry Pi OS Lite (64-bit, Linux) with a Shadow Explorer written for the Pi. Android apps do not run on it.

## Install

1. Download [ShadowPiOS.img.xz](https://github.com/shadowakira88-lgtm/shadow-raspbery-os/releases/latest/download/ShadowPiOS.img.xz).
2. In Raspberry Pi Imager choose **Use custom**, pick that file, and write it to an SD card of 16 GB or more (8 GB is the
   minimum). Say **No** to the Imager's own customisation, it is not used here.
3. Put the card in the Pi, connect LAN and HDMI, then power. The first start takes a minute or two longer.
4. On the phone: Shadow Explorer, Add device, Scan QR.

**No monitor?** With LAN, start the Pi once, shut it down after two minutes by unplugging, put the card in a PC and open
`SHADOW-PAIR.html` on the `bootfs` drive: it has the QR code. For Wi-Fi, fill in `shadow-setup.txt` on that drive first.

## What it does

- Files on the SD card and on USB drives (NTFS, exFAT, FAT32, ext4, btrfs), and on every paired device.
- Downloads sent by Shadow Browser and Shadow Kodi: links, video pages (yt-dlp) and torrents with their subtitles.
- Plays video on the TV with mpv, continues where you stopped, and takes "play on" (cast) from a paired phone.
- Remote control from the phone, also when no TV is connected.
- Keyboard, mouse, gamepads and keypads, with button mapping in Settings.
- Optional: network folder (SMB), internet address publishing, UPnP, SSH. All off until switched on.

| Button | Lists | Video |
| --- | --- | --- |
| Arrows | Move | Seek 10 s, volume |
| OK / A | Open | Pause |
| Back / B / Esc | Back | Stop |
| Menu / Y / F2 / right click | Copy, move, rename, delete | Next subtitle |
| L1, R1 / Page Up, Page Down | | Previous, next video |
| Start / F9 | Home | Stop |

## How it is put together

- `app/shadow` the program (Python): `server.py` speaks the same `/api` as the Android and Windows apps, on port 8443.
- `app/web` the page shown on the TV, only reachable from the Pi itself.
- `app/sys` services, the screen session and `shadow-ctl`, the only part that runs as root.
- `os` turns the newest official Raspberry Pi OS Lite into the image, then starts it in a container and checks it.
- Every push to `main` builds a release. A Pi updates itself from it in Settings, and goes back to the old version if the
  new one does not start.

Icons: Phosphor Icons (MIT).
