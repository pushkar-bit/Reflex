"""macOS native hooks (Accessibility, global input monitor, global hotkeys) with safe fallbacks.

Pure-Python routing helpers (`HotkeyMatcher`, `InputEventRouter`) are always available
and unit-tested without macOS permissions. Native `pyobjc` hooks activate only when
optional dependencies and macOS Accessibility permission are granted.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, FrozenSet, Optional

from reflex.contracts.frames import Region
from reflex.perception.pointer_tracker import UIElementCandidate
from reflex.tasks.takeover import HumanTakeoverController


@dataclass(frozen=True)
class HotkeyBinding:
    """Modifier + key combination triggering an OS-level Reflex control."""

    name: str
    modifiers: FrozenSet[str]
    key: str


DEFAULT_STOP_HOTKEY = HotkeyBinding(
    name="emergency_stop",
    modifiers=frozenset({"ctrl", "alt", "shift"}),
    key="s",
)
DEFAULT_PAUSE_HOTKEY = HotkeyBinding(
    name="toggle_pause",
    modifiers=frozenset({"ctrl", "alt", "shift"}),
    key="p",
)


class HotkeyMatcher:
    """Matches incoming keyboard modifier/key events against registered global shortcuts."""

    def __init__(
        self,
        *,
        stop_hotkey: HotkeyBinding = DEFAULT_STOP_HOTKEY,
        pause_hotkey: HotkeyBinding = DEFAULT_PAUSE_HOTKEY,
    ) -> None:
        self.stop_hotkey = stop_hotkey
        self.pause_hotkey = pause_hotkey

    def match(self, modifiers: FrozenSet[str], key: str) -> Optional[str]:
        norm_mods = frozenset(m.lower() for m in modifiers)
        norm_key = key.lower()
        if norm_key == self.stop_hotkey.key.lower() and self.stop_hotkey.modifiers.issubset(norm_mods):
            return self.stop_hotkey.name
        if norm_key == self.pause_hotkey.key.lower() and self.pause_hotkey.modifiers.issubset(norm_mods):
            return self.pause_hotkey.name
        return None


class InputEventRouter:
    """Routes OS mouse/keyboard events to hotkeys or HumanTakeoverController."""

    def __init__(
        self,
        takeover: HumanTakeoverController,
        *,
        on_stop: Callable[[str], None],
        on_pause: Callable[[str], None],
        hotkey_matcher: Optional[HotkeyMatcher] = None,
    ) -> None:
        self.takeover = takeover
        self._on_stop = on_stop
        self._on_pause = on_pause
        self.hotkeys = hotkey_matcher or HotkeyMatcher()

    def handle_key(
        self,
        key: str,
        modifiers: FrozenSet[str] = frozenset(),
        *,
        origin_is_agent: bool = False,
    ) -> str:
        """Process a key event; return action taken ('stop', 'pause', 'takeover', or 'ignored')."""
        matched = self.hotkeys.match(modifiers, key)
        if matched == "emergency_stop":
            self._on_stop("global_hotkey_stop")
            return "stop"
        if matched == "toggle_pause":
            self._on_pause("global_hotkey_pause")
            return "pause"
        triggered = self.takeover.observe_input_event("keyboard", origin_is_agent=origin_is_agent)
        return "takeover" if triggered else "ignored"

    def handle_pointer(
        self,
        event_kind: str = "mouse_move",
        *,
        origin_is_agent: bool = False,
    ) -> str:
        """Process a pointer event; return 'takeover' or 'ignored'."""
        triggered = self.takeover.observe_input_event(event_kind, origin_is_agent=origin_is_agent)
        return "takeover" if triggered else "ignored"


class MacOSAccessibilityReader:
    """Reads live UI elements via macOS AXUIElement (`pyobjc`) with safe unavailable fallback."""

    def __init__(self) -> None:
        self._ax_available: Optional[bool] = None

    @property
    def available(self) -> bool:
        if self._ax_available is None:
            try:
                import ApplicationServices  # type: ignore[import-untyped]  # noqa: F401
                import Quartz  # type: ignore[import-untyped]  # noqa: F401

                self._ax_available = True
            except ImportError:
                self._ax_available = False
        return self._ax_available

    def read_focused_candidates(self, display_id: str = "primary") -> list[UIElementCandidate]:
        """Return Accessibility UI elements for the frontmost app, or [] if unavailable."""
        if not self.available:
            return []
        try:
            import ApplicationServices as AS  # type: ignore[import-untyped]
            import AppKit  # type: ignore[import-untyped]
        except ImportError:
            return []

        if not bool(AS.AXIsProcessTrusted()):
            return []

        workspace = AppKit.NSWorkspace.sharedWorkspace()
        front_app = workspace.frontmostApplication()
        if front_app is None:
            return []
        pid = int(front_app.processIdentifier())
        app_ref = AS.AXUIElementCreateApplication(pid)
        err, focused_win = AS.AXUIElementCopyAttributeValue(
            app_ref, AS.kAXFocusedWindowAttribute, None
        )
        if err != 0 or focused_win is None:
            return []

        candidates: list[UIElementCandidate] = []
        self._collect(AS, focused_win, display_id, candidates, depth=0, max_depth=3, max_items=60)
        return candidates

    def _collect(
        self,
        as_mod: object,
        element: object,
        display_id: str,
        out: list[UIElementCandidate],
        *,
        depth: int,
        max_depth: int,
        max_items: int,
    ) -> None:
        if depth > max_depth or len(out) >= max_items:
            return
        copy_attr = getattr(as_mod, "AXUIElementCopyAttributeValue")
        err_role, role = copy_attr(element, getattr(as_mod, "kAXRoleAttribute"), None)
        err_title, title = copy_attr(element, getattr(as_mod, "kAXTitleAttribute"), None)
        err_pos, pos_val = copy_attr(element, getattr(as_mod, "kAXPositionAttribute"), None)
        err_size, size_val = copy_attr(element, getattr(as_mod, "kAXSizeAttribute"), None)

        if err_pos == 0 and err_size == 0 and pos_val is not None and size_val is not None:
            ax_get = getattr(as_mod, "AXValueGetValue")
            ok_p, pt = ax_get(pos_val, getattr(as_mod, "kAXValueCGPointType"), None)
            ok_s, sz = ax_get(size_val, getattr(as_mod, "kAXValueCGSizeType"), None)
            if ok_p and ok_s and sz.width > 1 and sz.height > 1:
                label = str(title) if err_title == 0 and title else str(role or "element")
                out.append(
                    UIElementCandidate(
                        element_id=f"ax-{len(out)}",
                        label=label[:64],
                        role=str(role or "AXUnknown") if err_role == 0 else "AXUnknown",
                        region=Region(
                            x=int(pt.x),
                            y=int(pt.y),
                            width=max(1, int(sz.width)),
                            height=max(1, int(sz.height)),
                        ),
                        display_id=display_id,
                        source="accessibility",
                    )
                )

        err_children, children = copy_attr(element, getattr(as_mod, "kAXChildrenAttribute"), None)
        if err_children == 0 and children:
            for child in list(children)[:20]:
                if len(out) >= max_items:
                    break
                self._collect(
                    as_mod,
                    child,
                    display_id,
                    out,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_items=max_items,
                )


class MacOSGlobalInputMonitor:
    """Optional CGEventTap listener feeding live OS input into `InputEventRouter`."""

    def __init__(self, router: InputEventRouter) -> None:
        self.router = router
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._run_loop: Optional[object] = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> tuple[bool, str]:
        """Start monitoring if Quartz + Accessibility permission are available."""
        try:
            import ApplicationServices as AS  # type: ignore[import-untyped]
            import Quartz  # type: ignore[import-untyped]
        except ImportError:
            return False, "pyobjc-framework-Quartz / ApplicationServices not installed"

        if not bool(AS.AXIsProcessTrusted()):
            return (
                False,
                "Accessibility permission not granted (System Settings -> Privacy & Security -> Accessibility)",
            )

        if self._running:
            return True, "already running"

        def _loop() -> None:
            mask = (
                Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventRightMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
            )

            def _cb(_proxy: object, etype: int, event: object, _refcon: object) -> object:
                if etype in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown):
                    self.router.handle_pointer("mouse_click", origin_is_agent=False)
                elif etype == Quartz.kCGEventKeyDown:
                    flags = Quartz.CGEventGetFlags(event)
                    mods: set[str] = set()
                    if flags & Quartz.kCGEventFlagMaskControl:
                        mods.add("ctrl")
                    if flags & Quartz.kCGEventFlagMaskAlternate:
                        mods.add("alt")
                    if flags & Quartz.kCGEventFlagMaskShift:
                        mods.add("shift")
                    if flags & Quartz.kCGEventFlagMaskCommand:
                        mods.add("cmd")
                    keycode = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode))
                    key_name = {1: "s", 35: "p"}.get(keycode, f"code_{keycode}")
                    self.router.handle_key(key_name, frozenset(mods), origin_is_agent=False)
                return event

            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionListenOnly,
                mask,
                _cb,
                None,
            )
            if tap is None:
                self._running = False
                return
            source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            rl = Quartz.CFRunLoopGetCurrent()
            self._run_loop = rl
            Quartz.CFRunLoopAddSource(rl, source, Quartz.kCFRunLoopCommonModes)
            Quartz.CGEventTapEnable(tap, True)
            self._running = True
            Quartz.CFRunLoopRun()
            self._running = False

        self._thread = threading.Thread(target=_loop, name="reflex-input-monitor", daemon=True)
        self._thread.start()
        return True, "started"

    def stop(self) -> None:
        if self._run_loop is not None:
            try:
                import Quartz  # type: ignore[import-untyped]

                Quartz.CFRunLoopStop(self._run_loop)
            except Exception:
                pass
            self._run_loop = None
        self._running = False
