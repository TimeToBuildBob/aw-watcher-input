"""Exercise evdev event handling without hardware or the optional evdev package."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aw_watcher_input.listeners_wayland import (
    EvdevKeyboardListener,
    EvdevMouseListener,
    _is_mouse,
)

ECODES = SimpleNamespace(
    EV_KEY=1,
    EV_REL=2,
    EV_ABS=3,
    KEY_A=30,
    KEY_Z=44,
    KEY_SPACE=57,
    KEY_ENTER=28,
    KEY_LEFTCTRL=29,
    BTN_MISC=256,
    KEY_OK=352,
    BTN_MOUSE=272,
    BTN_LEFT=272,
    BTN_TASK=279,
    BTN_JOYSTICK=288,
    BTN_TOOL_PEN=320,
    BTN_TOOL_FINGER=325,
    BTN_TOUCH=330,
    BTN_TOOL_DOUBLETAP=333,
    BTN_TOOL_TRIPLETAP=334,
    BTN_TOOL_QUADTAP=335,
    ABS_X=0,
    ABS_Y=1,
    REL_X=0,
    REL_Y=1,
    REL_HWHEEL=6,
    REL_WHEEL=8,
)


HYBRID_CAPS = {
    ECODES.EV_KEY: [ECODES.KEY_A, ECODES.BTN_LEFT],
    ECODES.EV_REL: [ECODES.REL_X, ECODES.REL_Y],
}
KEYBOARD_CAPS = {ECODES.EV_KEY: [ECODES.KEY_A, ECODES.KEY_SPACE]}
GAMEPAD_CAPS = {
    ECODES.EV_KEY: [ECODES.BTN_JOYSTICK],
    ECODES.EV_ABS: [ECODES.ABS_X, ECODES.ABS_Y],
}
TOUCHPAD_CAPS = {
    ECODES.EV_KEY: [
        ECODES.BTN_LEFT,
        ECODES.BTN_TOOL_FINGER,
        ECODES.BTN_TOUCH,
        ECODES.BTN_TOOL_DOUBLETAP,
    ],
    ECODES.EV_ABS: [ECODES.ABS_X, ECODES.ABS_Y],
}


class Device:
    def __init__(
        self, events=(), path="/dev/input/event0", name="test-device", caps=None
    ):
        self.events = events
        self.path = path
        self.name = name
        self.caps = HYBRID_CAPS if caps is None else caps
        self.closed = False

    def capabilities(self, absinfo=True):
        # The real evdev returns (code, AbsInfo) pairs for EV_ABS unless
        # absinfo=False; the classifiers must ask for plain codes.
        assert absinfo is False, "classifiers must call capabilities(absinfo=False)"
        return self.caps

    def read_loop(self):
        return iter(self.events)

    def close(self):
        self.closed = True


class IdleDevice(Device):
    """A device whose read_loop blocks until the listener is stopped."""

    def __init__(self, stop_event, path, name="idle-device"):
        super().__init__(path=path, name=name)
        self._stop_event = stop_event

    def read_loop(self):
        while not self._stop_event.is_set():
            self._stop_event.wait(0.05)
        return
        yield  # pragma: no cover - makes this a generator


class FakeEvdev:
    """Minimal stand-in for the evdev module, with a mutable device list."""

    def __init__(self, paths):
        self.ecodes = ECODES
        self.paths = list(paths)
        self.opened = {}
        self.open_count = {}

    def list_devices(self):
        return list(self.paths)

    def InputDevice(self, path):
        if path not in self.opened:
            raise OSError(f"no such device: {path}")
        self.open_count[path] = self.open_count.get(path, 0) + 1
        return self.opened[path]


def event(event_type, code, value):
    return SimpleNamespace(type=event_type, code=code, value=value)


class MouseEventsTest(unittest.TestCase):
    def setUp(self):
        self.evdev = patch.dict(sys.modules, {"evdev": SimpleNamespace(ecodes=ECODES)})
        self.evdev.start()
        self.addCleanup(self.evdev.stop)

    def test_only_mouse_buttons_count_as_clicks(self):
        device = Device(
            [
                event(ECODES.EV_KEY, ECODES.KEY_LEFTCTRL, 1),
                event(ECODES.EV_KEY, ECODES.BTN_LEFT, 1),
                event(ECODES.EV_KEY, ECODES.BTN_LEFT, 0),
                event(ECODES.EV_KEY, ECODES.BTN_LEFT, 2),
                event(ECODES.EV_KEY, ECODES.BTN_TASK, 1),
                event(ECODES.EV_KEY, ECODES.BTN_JOYSTICK, 1),
                event(ECODES.EV_REL, ECODES.REL_X, -7),
                event(ECODES.EV_REL, ECODES.REL_WHEEL, -1),
            ]
        )
        listener = EvdevMouseListener()
        listener._read_events(device)
        self.assertEqual(
            listener.next_event(),
            {"clicks": 2, "deltaX": 7, "deltaY": 0, "scrollX": 0, "scrollY": 1},
        )
        self.assertTrue(device.closed)
        self.assertEqual(listener.next_event()["clicks"], 0)

    def test_hybrid_keyboard_pointer_is_still_a_mouse(self):
        self.assertTrue(_is_mouse(Device()))

    def test_touchpad_is_a_mouse_but_tablet_is_not(self):
        self.assertTrue(_is_mouse(Device(caps=TOUCHPAD_CAPS)))
        tablet = {
            ECODES.EV_KEY: TOUCHPAD_CAPS[ECODES.EV_KEY] + [ECODES.BTN_TOOL_PEN],
            ECODES.EV_ABS: [ECODES.ABS_X, ECODES.ABS_Y],
        }
        self.assertFalse(_is_mouse(Device(caps=tablet)))
        keyboard = {ECODES.EV_KEY: [ECODES.KEY_A, ECODES.KEY_SPACE]}
        self.assertFalse(_is_mouse(Device(caps=keyboard)))

    def test_touchpad_motion_counts_within_strokes_only(self):
        K, A = ECODES.EV_KEY, ECODES.EV_ABS
        device = Device(
            [
                # One-finger stroke: 100 -> 130 -> 120 in X, 50 -> 70 in Y.
                event(K, ECODES.BTN_TOUCH, 1),
                event(K, ECODES.BTN_TOOL_FINGER, 1),
                event(A, ECODES.ABS_X, 100),
                event(A, ECODES.ABS_Y, 50),
                event(A, ECODES.ABS_X, 130),
                event(A, ECODES.ABS_Y, 70),
                event(A, ECODES.ABS_X, 120),
                # Lift, then touch down elsewhere: the jump is not movement.
                event(K, ECODES.BTN_TOUCH, 0),
                event(K, ECODES.BTN_TOOL_FINGER, 0),
                event(K, ECODES.BTN_TOUCH, 1),
                event(K, ECODES.BTN_TOOL_FINGER, 1),
                event(A, ECODES.ABS_X, 900),
                event(A, ECODES.ABS_X, 905),
                # Second finger lands: two-finger motion is scrolling.
                event(K, ECODES.BTN_TOOL_DOUBLETAP, 1),
                event(K, ECODES.BTN_TOOL_FINGER, 0),
                event(A, ECODES.ABS_Y, 300),
                event(A, ECODES.ABS_Y, 340),
                event(A, ECODES.ABS_X, 910),
                event(A, ECODES.ABS_X, 916),
                # A third finger lands: a desktop gesture, not scrolling.
                event(K, ECODES.BTN_TOOL_TRIPLETAP, 1),
                event(K, ECODES.BTN_TOOL_DOUBLETAP, 0),
                event(A, ECODES.ABS_X, 100),
                event(A, ECODES.ABS_X, 400),
                event(K, ECODES.BTN_TOOL_TRIPLETAP, 0),
                # Clickpad press.
                event(K, ECODES.BTN_LEFT, 1),
                event(K, ECODES.BTN_LEFT, 0),
                # Hover (no finger tool down) is ignored.
                event(K, ECODES.BTN_TOOL_DOUBLETAP, 0),
                event(K, ECODES.BTN_TOUCH, 0),
                event(A, ECODES.ABS_X, 0),
                event(A, ECODES.ABS_X, 500),
                # A hover-capable pad keeps the finger tool down without contact.
                event(K, ECODES.BTN_TOOL_FINGER, 1),
                event(A, ECODES.ABS_X, 600),
                event(A, ECODES.ABS_X, 700),
            ],
            caps=TOUCHPAD_CAPS,
        )
        listener = EvdevMouseListener()
        listener._read_events(device)
        self.assertEqual(
            listener.next_event(),
            {"clicks": 1, "deltaX": 45, "deltaY": 20, "scrollX": 6, "scrollY": 40},
        )


class KeyboardEventsTest(unittest.TestCase):
    def setUp(self):
        self.evdev = patch.dict(sys.modules, {"evdev": SimpleNamespace(ecodes=ECODES)})
        self.evdev.start()
        self.addCleanup(self.evdev.stop)

    def test_mouse_buttons_are_not_counted_as_key_presses(self):
        # Hybrid devices (e.g. a Logitech Unifying receiver) are read by both
        # listeners, so the keyboard reader must not count BTN_* codes.
        device = Device(
            [
                event(ECODES.EV_KEY, ECODES.KEY_A, 1),
                event(ECODES.EV_KEY, ECODES.KEY_A, 0),
                event(ECODES.EV_KEY, ECODES.KEY_A, 2),
                event(ECODES.EV_KEY, ECODES.BTN_LEFT, 1),
                event(ECODES.EV_KEY, ECODES.BTN_TASK, 1),
                event(ECODES.EV_KEY, ECODES.KEY_LEFTCTRL, 1),
                # A combo node's touchpad reports touch and tool buttons.
                event(ECODES.EV_KEY, ECODES.BTN_TOUCH, 1),
                event(ECODES.EV_KEY, ECODES.BTN_TOOL_FINGER, 1),
            ]
        )
        listener = EvdevKeyboardListener()
        listener._read_events(device)
        # KEY_A and KEY_LEFTCTRL count; buttons do not, and the KEY_A repeat
        # (value 2) is ignored.
        self.assertEqual(listener.next_event(), {"presses": 2})
        self.assertTrue(device.closed)


class RescanTest(unittest.TestCase):
    """A device that appears after start() must be picked up without a restart."""

    def setUp(self):
        self.fake = FakeEvdev(["/dev/input/event1"])
        self.evdev = patch.dict(sys.modules, {"evdev": self.fake})
        self.evdev.start()
        self.addCleanup(self.evdev.stop)

    def test_new_device_is_attached_on_rescan(self):
        listener = EvdevKeyboardListener()
        self.addCleanup(listener.stop)

        self.fake.opened["/dev/input/event1"] = IdleDevice(
            listener._stop_event, "/dev/input/event1"
        )
        listener._scan(self.fake)
        self.assertEqual(sorted(listener._devices), ["/dev/input/event1"])

        # A Bluetooth device reconnects as a new event node.
        self.fake.opened["/dev/input/event9"] = IdleDevice(
            listener._stop_event, "/dev/input/event9"
        )
        self.fake.paths.append("/dev/input/event9")

        listener._scan(self.fake)
        self.assertEqual(
            sorted(listener._devices), ["/dev/input/event1", "/dev/input/event9"]
        )

        # Repeated scans must not attach a second reader to the same path.
        listener._scan(self.fake)
        self.assertEqual(len(listener._threads), 2)

    def test_disconnected_device_is_forgotten_and_can_return(self):
        listener = EvdevKeyboardListener()
        self.addCleanup(listener.stop)

        device = IdleDevice(listener._stop_event, "/dev/input/event1")
        self.fake.opened["/dev/input/event1"] = device
        listener._scan(self.fake)
        self.assertEqual(sorted(listener._devices), ["/dev/input/event1"])

        # The reader thread exits when the device goes away.
        listener._stop_event.set()
        for thread in list(listener._threads):
            thread.join(timeout=2.0)
        self.assertEqual(listener._devices, {})

        # A reconnected node at the same path is attached again.
        listener._stop_event.clear()
        self.fake.opened["/dev/input/event1"] = IdleDevice(
            listener._stop_event, "/dev/input/event1"
        )
        listener._scan(self.fake)
        self.assertEqual(sorted(listener._devices), ["/dev/input/event1"])

    def test_device_unplugged_during_scan_is_skipped(self):
        listener = EvdevKeyboardListener()
        self.addCleanup(listener.stop)

        class UnpluggedDevice(Device):
            def capabilities(self, absinfo=True):
                raise OSError(19, "No such device")

        gone = UnpluggedDevice(path="/dev/input/event1")
        self.fake.opened["/dev/input/event1"] = gone
        listener._scan(self.fake)
        self.assertEqual(listener._devices, {})
        self.assertTrue(gone.closed)

    def test_rejected_node_is_not_reopened_until_replugged(self):
        listener = EvdevKeyboardListener()
        self.addCleanup(listener.stop)
        path = "/dev/input/event1"
        self.fake.opened[path] = Device(path=path, caps=GAMEPAD_CAPS)

        node = {"id": (100, 1)}
        with patch(
            "aw_watcher_input.listeners_wayland._node_id",
            side_effect=lambda p: node["id"],
        ):
            listener._scan(self.fake)
            listener._scan(self.fake)
            # Opening wakes autosuspended USB devices, so a rejected node is
            # probed once, not on every rescan.
            self.assertEqual(self.fake.open_count[path], 1)

            # Replugging creates a new node at the same path: probe it again.
            self.fake.opened[path] = IdleDevice(listener._stop_event, path)
            node["id"] = (101, 2)
            listener._scan(self.fake)
        self.assertEqual(self.fake.open_count[path], 2)
        self.assertEqual(sorted(listener._devices), [path])


class CreateListenersTest(unittest.TestCase):
    """The factory must fall back to pynput when evdev cannot be imported."""

    def test_falls_back_to_pynput_when_evdev_missing(self):
        from aw_watcher_afk.listeners import KeyboardListener, MouseListener
        from aw_watcher_input.main import _create_listeners

        # sys.modules[name] = None makes `import name` raise ImportError.
        with patch.dict(sys.modules, {"evdev": None}):
            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
                keyboard, mouse = _create_listeners()

        self.assertIsInstance(keyboard, KeyboardListener)
        self.assertIsInstance(mouse, MouseListener)

    def test_uses_evdev_listeners_on_wayland_when_available(self):
        from aw_watcher_input.main import _create_listeners

        fake = FakeEvdev(["/dev/input/event0"])
        keyboard_device = Device(path="/dev/input/event0", caps=KEYBOARD_CAPS)
        fake.opened["/dev/input/event0"] = keyboard_device
        with patch.dict(sys.modules, {"evdev": fake}):
            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
                keyboard, mouse = _create_listeners()

        self.assertIsInstance(keyboard, EvdevKeyboardListener)
        self.assertIsInstance(mouse, EvdevMouseListener)
        self.assertTrue(keyboard_device.closed)

    def test_falls_back_to_pynput_when_only_a_gamepad_is_readable(self):
        from aw_watcher_afk.listeners import KeyboardListener, MouseListener
        from aw_watcher_input.main import _create_listeners

        # uaccess grants the seat user gamepads without the 'input' group;
        # evdev would then track nothing, so this must not select it.
        fake = FakeEvdev(["/dev/input/event5"])
        fake.opened["/dev/input/event5"] = Device(
            path="/dev/input/event5", caps=GAMEPAD_CAPS
        )
        with patch.dict(sys.modules, {"evdev": fake}):
            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
                keyboard, mouse = _create_listeners()

        self.assertIsInstance(keyboard, KeyboardListener)
        self.assertIsInstance(mouse, MouseListener)

    def test_falls_back_to_pynput_when_no_device_is_readable(self):
        from aw_watcher_afk.listeners import KeyboardListener, MouseListener
        from aw_watcher_input.main import _create_listeners

        # evdev imports, but list_devices() hides nodes without read access,
        # as for a user not (yet) in the 'input' group.
        fake = FakeEvdev([])
        with patch.dict(sys.modules, {"evdev": fake}):
            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
                keyboard, mouse = _create_listeners()

        self.assertIsInstance(keyboard, KeyboardListener)
        self.assertIsInstance(mouse, MouseListener)
