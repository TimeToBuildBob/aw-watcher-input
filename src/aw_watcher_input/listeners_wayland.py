"""
Evdev-based keyboard and mouse listeners for Wayland.

Drop-in replacements for the pynput-based listeners from aw-watcher-afk
when running under Wayland, where pynput cannot capture global input events.

Requires the ``evdev`` package and read access to ``/dev/input/event*``
devices — typically via membership in the ``input`` group. That membership
lets every process of the user read raw input from all devices, keystrokes
included; this watcher only counts events, but the grant is session-wide.

Units differ from the X11 (pynput) listener: Wayland gives clients no global
cursor position, so ``deltaX``/``deltaY`` are raw device units (mouse counts,
touchpad coordinates) rather than on-screen pixels. Treat them as an activity
magnitude, not a distance comparable across session types or devices.

Input is counted per device, not per login session: ``/dev/input`` nodes
belong to the seat, so with fast user switching, a greeter or a text VT, input
from another user on the same seat is counted into this user's bucket while
their session is inactive. Only counts are recorded, never key identities.

Devices are re-enumerated periodically: Bluetooth peripherals reconnect after
idle or suspend, USB devices are replugged, and docking stations re-appear as
new ``/dev/input/eventN`` nodes. Without a rescan those devices would silently
stop contributing input until the process restarted.
"""

import logging
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from aw_watcher_afk.listeners import EventFactory

logger = logging.getLogger(__name__)

#: How often to re-scan ``/dev/input`` for devices that appeared after start().
RESCAN_INTERVAL = 5.0


def _is_keyboard(device) -> bool:
    """Return True if *device* looks like a real keyboard (not a gamepad)."""
    import evdev

    caps = device.capabilities(absinfo=False)
    if evdev.ecodes.EV_KEY not in caps:
        return False
    keys = set(caps[evdev.ecodes.EV_KEY])
    # Require ordinary keyboard keys to exclude gamepads / remotes.
    keyboard_markers = {
        evdev.ecodes.KEY_SPACE,
        evdev.ecodes.KEY_ENTER,
        evdev.ecodes.KEY_A,
        evdev.ecodes.KEY_Z,
    }
    return bool(keys & keyboard_markers)


def _is_mouse(device) -> bool:
    """Return True if *device* is a relative pointer (mouse, trackpoint) or a touchpad.

    Hybrid keyboard+pointer devices can be read by both listeners: the mouse
    reader filters button codes so keyboard presses are not counted as clicks.
    """
    import evdev

    caps = device.capabilities(absinfo=False)
    rel = set(caps.get(evdev.ecodes.EV_REL, ()))
    if evdev.ecodes.REL_X in rel and evdev.ecodes.REL_Y in rel:
        return True
    return _is_touchpad(evdev, caps)


def _is_touchpad(evdev, caps) -> bool:
    """Return True for absolute-axis touchpads, the usual laptop pointer.

    Uses udev's touchpad heuristic: ``ABS_X``/``ABS_Y`` plus ``BTN_TOOL_FINGER``,
    and no ``BTN_TOOL_PEN`` (graphics tablets also report finger tools).
    """
    abs_axes = set(caps.get(evdev.ecodes.EV_ABS, ()))
    keys = set(caps.get(evdev.ecodes.EV_KEY, ()))
    return (
        evdev.ecodes.ABS_X in abs_axes
        and evdev.ecodes.ABS_Y in abs_axes
        and evdev.ecodes.BTN_TOOL_FINGER in keys
        and evdev.ecodes.BTN_TOOL_PEN not in keys
    )


def _is_mouse_button(evdev, code: int) -> bool:
    """Return True if *code* is a mouse button rather than a keyboard key."""
    return evdev.ecodes.BTN_MOUSE <= code < evdev.ecodes.BTN_JOYSTICK


def _is_button(evdev, code: int) -> bool:
    """Return True if *code* is any button: mouse, touch, tool, gamepad, etc.

    Keyboard covers and combo receivers can report touch and tool buttons on
    the same node as their keys, so these must not count as key presses.
    """
    return evdev.ecodes.BTN_MISC <= code < evdev.ecodes.KEY_OK


def has_trackable_device() -> bool:
    """Return True if any readable ``/dev/input`` node is a keyboard or pointer.

    Readable alone is not enough: systemd's uaccess rules grant the seat user
    access to gamepads and joysticks, which neither listener tracks, so a user
    outside the ``input`` group can still see a non-empty device list.
    """
    import evdev

    for path in evdev.list_devices():
        try:
            device = evdev.InputDevice(path)
        except OSError:
            continue
        try:
            if _is_keyboard(device) or _is_mouse(device):
                return True
        except OSError:
            # Unplugged between open and the capabilities ioctl.
            pass
        finally:
            device.close()
    return False


def _node_id(path: str) -> Optional[Tuple[int, int]]:
    """Identify a device node without opening it (inode and ctime).

    A replugged device gets a freshly created node, so the identity changes
    even when the kernel reuses the ``eventN`` name.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_ctime_ns)


class _EvdevListener(EventFactory):
    """Shared evdev plumbing: device discovery, reader threads, hotplug rescan.

    Subclasses provide ``_kind``, ``_matches()``, ``_reset_data()`` and
    ``_read_events()``.
    """

    #: Label used in log messages and thread names ("keyboard"/"mouse").
    _kind = "device"

    def __init__(self, rescan_interval: float = RESCAN_INTERVAL) -> None:
        EventFactory.__init__(self)
        self.logger = logger.getChild(f"{self._kind}_wayland")
        self._threads: List[threading.Thread] = []
        self._devices: Dict[str, Any] = {}
        # Nodes that did not match, so rescans skip them without reopening:
        # opening an evdev node runs the driver's open hook, which resumes an
        # autosuspended USB device.
        self._rejected: Dict[str, Tuple[int, int]] = {}
        self._devices_lock = threading.Lock()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._rescan_interval = rescan_interval
        self._supervisor: Optional[threading.Thread] = None

    # -- subclass hooks ---------------------------------------------------

    def _matches(self, device) -> bool:
        raise NotImplementedError

    def _read_events(self, device) -> None:
        raise NotImplementedError

    @staticmethod
    def _evdev():
        import evdev

        return evdev

    # -- lifecycle --------------------------------------------------------

    def start(self) -> None:
        try:
            evdev = self._evdev()
        except ImportError:
            self.logger.warning(
                "evdev not installed; Wayland %s tracking unavailable. "
                "Install it with: pip install evdev",
                self._kind,
            )
            return

        self._stop_event.clear()
        self._scan(evdev)

        # Snapshot: a reader thread may detach its device at any time.
        with self._devices_lock:
            names = [d.name for d in self._devices.values()]
        if names:
            self.logger.info(
                "Wayland %s listener started for %d device(s): %s",
                self._kind,
                len(names),
                names,
            )
        else:
            self.logger.warning(
                "No %s devices found in /dev/input/. "
                "Ensure you are in the 'input' group: sudo usermod -aG input $USER",
                self._kind,
            )

        self._supervisor = threading.Thread(
            target=self._watch_devices,
            name=f"evdev-{self._kind}-rescan",
            daemon=True,
        )
        self._supervisor.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._devices_lock:
            devices = list(self._devices.values())
            self._devices.clear()
        for device in devices:
            try:
                device.close()
            except (OSError, IOError):
                # Device already closed or yanked during shutdown.
                pass
        with self._devices_lock:
            threads = list(self._threads)
            self._threads.clear()
        for t in threads:
            t.join(timeout=2.0)
        if self._supervisor is not None:
            self._supervisor.join(timeout=2.0)
            self._supervisor = None

    def is_alive(self) -> bool:
        with self._devices_lock:
            return any(t.is_alive() for t in self._threads)

    def next_event(self) -> dict:
        with self._lock:
            self.new_event.clear()
            data = dict(self.event_data)
            self._reset_data()
        return data

    # -- device discovery -------------------------------------------------

    def _scan(self, evdev) -> None:
        """Attach a reader thread to every matching device not already open."""
        for path in evdev.list_devices():
            if self._stop_event.is_set():
                return
            with self._devices_lock:
                if path in self._devices:
                    continue
            node_id = _node_id(path)
            if node_id is not None and self._rejected.get(path) == node_id:
                continue
            try:
                device = evdev.InputDevice(path)
            except (OSError, PermissionError):
                continue
            try:
                matches = self._matches(device)
            except OSError:
                # Unplugged between open and the capabilities ioctl.
                device.close()
                continue
            if not matches:
                device.close()
                if node_id is not None:
                    self._rejected[path] = node_id
                continue

            thread = threading.Thread(
                target=self._read_events,
                args=(device,),
                name=f"evdev-{self._kind}-{path}",
                daemon=True,
            )
            with self._devices_lock:
                # Another rescan may have attached this path meanwhile.
                if path in self._devices:
                    device.close()
                    continue
                self._devices[path] = device
                self._threads.append(thread)
            self.logger.debug("Attached %s device %s", self._kind, device.path)
            thread.start()

    def _watch_devices(self) -> None:
        evdev = self._evdev()
        while not self._stop_event.wait(self._rescan_interval):
            try:
                self._scan(evdev)
            except (
                Exception
            ) as exc:  # noqa: BLE001 - a rescan must never kill the watcher
                self.logger.debug("Device rescan failed: %s", exc)

    def _detach(self, device) -> None:
        """Forget a device whose reader thread has finished (disconnected)."""
        current = threading.current_thread()
        with self._devices_lock:
            self._devices.pop(device.path, None)
            self._threads = [t for t in self._threads if t is not current]


class EvdevKeyboardListener(_EvdevListener):
    """Keyboard listener using evdev — Wayland-compatible."""

    _kind = "keyboard"

    def _matches(self, device) -> bool:
        return _is_keyboard(device)

    def _reset_data(self) -> None:
        self.event_data = {"presses": 0}

    def _read_events(self, device) -> None:
        evdev = self._evdev()

        try:
            for event in device.read_loop():
                if self._stop_event.is_set():
                    break
                # Only count key-press events (value == 1); ignore repeats (value == 2).
                # Buttons are excluded: hybrid devices are also read by the
                # mouse listener, which counts mouse buttons as clicks.
                if (
                    event.type == evdev.ecodes.EV_KEY
                    and event.value == 1
                    and not _is_button(evdev, event.code)
                ):
                    with self._lock:
                        self.event_data["presses"] += 1
                    self.new_event.set()
        except (OSError, IOError):
            self.logger.debug("Keyboard device %s disconnected", device.path)
        finally:
            self._detach(device)
            try:
                device.close()
            except (OSError, IOError):
                # Device already closed or yanked during shutdown.
                pass


class EvdevMouseListener(_EvdevListener):
    """Mouse/pointer listener using evdev — Wayland-compatible."""

    _kind = "mouse"

    def _matches(self, device) -> bool:
        return _is_mouse(device)

    def _reset_data(self) -> None:
        self.event_data = {
            "clicks": 0,
            "deltaX": 0,
            "deltaY": 0,
            "scrollX": 0,
            "scrollY": 0,
        }

    def _read_events(self, device) -> None:
        evdev = self._evdev()
        ecodes = evdev.ecodes
        # Touchpads report absolute finger positions. Movement is the change
        # between consecutive positions while the same finger set stays down;
        # a touch, lift or finger-count change starts a new stroke, so the
        # jump between strokes is not counted as movement. Some touchpads also
        # report positions of a hovering finger, so movement needs BTN_TOUCH.
        last_abs: Dict[int, Optional[int]] = {ecodes.ABS_X: None, ecodes.ABS_Y: None}
        fingers = 0
        touching = False
        tool_fingers = {
            ecodes.BTN_TOOL_FINGER: 1,
            ecodes.BTN_TOOL_DOUBLETAP: 2,
            ecodes.BTN_TOOL_TRIPLETAP: 3,
            ecodes.BTN_TOOL_QUADTAP: 4,
        }

        try:
            for event in device.read_loop():
                if self._stop_event.is_set():
                    break
                if event.type == ecodes.EV_KEY and event.code in tool_fingers:
                    if event.value == 1:
                        fingers = tool_fingers[event.code]
                    elif fingers == tool_fingers[event.code]:
                        fingers = 0
                    last_abs = dict.fromkeys(last_abs)
                elif event.type == ecodes.EV_KEY and event.code == ecodes.BTN_TOUCH:
                    touching = event.value != 0
                    last_abs = dict.fromkeys(last_abs)
                elif (
                    event.type == ecodes.EV_KEY
                    and event.value == 1
                    and _is_mouse_button(evdev, event.code)
                ):
                    # Only mouse buttons, not keyboard keys on hybrid devices.
                    # Clickpad presses arrive as BTN_LEFT; tap-to-click is
                    # synthesised by libinput and never reaches evdev.
                    with self._lock:
                        self.event_data["clicks"] += 1
                    self.new_event.set()
                elif event.type == ecodes.EV_REL:
                    with self._lock:
                        if event.code == ecodes.REL_X:
                            self.event_data["deltaX"] += abs(event.value)
                        elif event.code == ecodes.REL_Y:
                            self.event_data["deltaY"] += abs(event.value)
                        elif event.code == ecodes.REL_WHEEL:
                            self.event_data["scrollY"] += abs(event.value)
                        elif event.code == ecodes.REL_HWHEEL:
                            self.event_data["scrollX"] += abs(event.value)
                    self.new_event.set()
                elif event.type == ecodes.EV_ABS and event.code in last_abs:
                    previous = last_abs[event.code]
                    last_abs[event.code] = event.value
                    # Three and more fingers are desktop gestures, not scrolling.
                    if previous is None or fingers not in (1, 2) or not touching:
                        continue
                    # Two-finger motion is scrolling on a touchpad.
                    axis = "X" if event.code == ecodes.ABS_X else "Y"
                    field = f"scroll{axis}" if fingers == 2 else f"delta{axis}"
                    with self._lock:
                        self.event_data[field] += abs(event.value - previous)
                    self.new_event.set()
        except (OSError, IOError):
            self.logger.debug("Mouse device %s disconnected", device.path)
        finally:
            self._detach(device)
            try:
                device.close()
            except (OSError, IOError):
                # Device already closed or yanked during shutdown.
                pass
