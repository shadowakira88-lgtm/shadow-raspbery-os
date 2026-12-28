"""A pretend gamepad must come out as ordinary keys (needs root and /dev/uinput)."""
import os
import sys
import threading
import time

if not os.path.exists("/dev/uinput"):
    sys.exit("skipped: no /dev/uinput here" if os.environ.get("CI") is None else 0)
os.environ.setdefault("SHADOW_DATA", "/tmp/padtest")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
from evdev import AbsInfo, InputDevice, UInput, ecodes as e, list_devices  # noqa: E402
from shadow import config, screen  # noqa: E402

config.cfg["keymap"] = {"next": f"k{e.KEY_F13}", "ok": f"k{e.KEY_ENTER}"}
hat = AbsInfo(0, -1, 1, 0, 0, 0)
stick = AbsInfo(128, 0, 255, 0, 0, 0)
pad = UInput({e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_START], e.EV_ABS: [(e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat), (e.ABS_X, stick), (e.ABS_Y, stick)]}, name="Test pad")
kbd = UInput({e.EV_KEY: [e.KEY_F13, e.KEY_ENTER, e.KEY_A]}, name="Test keypad")
time.sleep(1)
screen.start()
time.sleep(3)
dev = next(d for d in map(InputDevice, list_devices()) if d.name == "Shadow virtual keys")
got = []
threading.Thread(target=lambda: [got.append(x.code) for x in dev.read_loop() if x.type == e.EV_KEY and x.value == 1], daemon=True).start()


def send(d, t, c, v):
    d.write(t, c, v); d.syn(); time.sleep(0.05)


for c in (e.BTN_SOUTH, e.BTN_EAST, e.BTN_START):
    send(pad, e.EV_KEY, c, 1); send(pad, e.EV_KEY, c, 0)
send(pad, e.EV_ABS, e.ABS_HAT0Y, 1); send(pad, e.EV_ABS, e.ABS_HAT0Y, 0)
send(pad, e.EV_ABS, e.ABS_X, 0); send(pad, e.EV_ABS, e.ABS_X, 128)
for c in (e.KEY_F13, e.KEY_ENTER, e.KEY_A):
    send(kbd, e.EV_KEY, c, 1); send(kbd, e.EV_KEY, c, 0)
time.sleep(0.3)
want = [e.KEY_ENTER, e.KEY_ESC, e.KEY_F9, e.KEY_DOWN, e.KEY_LEFT, e.KEY_PAGEDOWN]
assert got == want, (got, want)
got.clear()
send(pad, e.EV_ABS, e.ABS_HAT0Y, -1); time.sleep(1); send(pad, e.EV_ABS, e.ABS_HAT0Y, 0)
assert 4 <= len(got) <= 9 and set(got) == {e.KEY_UP}, got
n = len(got); time.sleep(0.5); assert len(got) == n, "keeps repeating after release"
screen.learned["on"] = True
send(kbd, e.EV_KEY, e.KEY_A, 1); send(kbd, e.EV_KEY, e.KEY_A, 0)
assert screen.learned["key"] == f"k{e.KEY_A}" and screen.learned["name"] == "A", screen.learned
got.clear(); screen.text("Hi!"); time.sleep(0.3)
assert got == [e.KEY_LEFTSHIFT, e.KEY_H, e.KEY_I, e.KEY_LEFTSHIFT, e.KEY_1], got
screen.move(0.1, 0.1); screen.tap(0.5, 0.5, 50); screen.scroll(0, 2)
print("gamepad, keypad, learning and typing work")
