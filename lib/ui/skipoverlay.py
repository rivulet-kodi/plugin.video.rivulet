# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""The "Skip intro" button drawn over the playing video.

`SkipOverlay` is the view `lib.skipcontrol.SkipController` drives from the
service's playback tick: a small non-modal `WindowXMLDialog`
(`DarkSkipDialog.xml`), opened with `show()` and never `doModal()`, which
would block the very loop that has to keep sampling the position and
closing it again. Like `RivuletProgress`/`RivuletBusy` it is deliberately
not a `ModalStackWindow`: it belongs to the service, not to the add-on
screen stack, and is opened and closed by one owner.

The window only records what the viewer did (`take_press`/`take_dismiss`);
the controller, on the service thread, acts on it. Kodi calls `onClick`/
`onAction` on its own GUI thread, so nothing here touches the player.

While it is up it owns the focus, so the arrow keys would stop seeking the
video: `onAction` forwards them as the player's step actions instead
(`_FORWARDED_ACTIONS`), and every other action (play/pause, stop, volume)
is not consumed by a dialog with one button and reaches the player on its
own. Back dismisses the overlay for the rest of that segment.

This module takes the add-on object as a parameter and imports nothing
from `lib.ui.compat`/`uicommon`: the service process must not pull in the
add-on screens' machinery for one button.
"""
import xbmc
import xbmcgui

#: DarkSkipDialog.xml
SKIP_BUTTON = 30400

#: Kodi's Back/PreviousMenu/NavBack action ids (`uicommon.BACK_ACTIONS`).
_BACK_ACTIONS = frozenset({9, 10, 92})

#: The button holds focus, so Kodi would spend the arrow keys moving it:
#: left/right/up/down (action ids 1-4) are replayed as the fullscreen
#: video's own small/big seek steps.
_FORWARDED_ACTIONS = {
    1: 'StepBack',
    2: 'StepForward',
    3: 'BigStepForward',
    4: 'BigStepBack',
}


class _SkipWindow(xbmcgui.WindowXMLDialog):
    """`DarkSkipDialog.xml`: records a press of the button or a Back."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pressed = False
        self.dismissed = False

    def onClick(self, control_id):  # noqa: N802 - Kodi's callback name
        if control_id == SKIP_BUTTON:
            self.pressed = True

    def onAction(self, action):  # noqa: N802 - Kodi's callback name
        action_id = action.getId()
        if action_id in _BACK_ACTIONS:
            self.dismissed = True
        elif action_id in _FORWARDED_ACTIONS:
            xbmc.executebuiltin('Action(%s)' % _FORWARDED_ACTIONS[action_id])


class SkipOverlay:
    """Show/hide one skip button. `addon` supplies the install path (the
    skin lives under it) and the localized label."""

    def __init__(self, addon):
        self._addon = addon
        self._window = None
        self._label_id = None

    def show(self, label_id):
        """Open the overlay (or relabel the open one) with string `label_id`."""
        if self._window is None:
            self._window = _SkipWindow(
                'DarkSkipDialog.xml', self._addon.getAddonInfo('path'), 'Default', '1080i')
            self._label_id = None
            self._window.show()
        if label_id != self._label_id:
            self._window.getControl(SKIP_BUTTON).setLabel(self._addon.getLocalizedString(label_id))
            self._label_id = label_id
        # Kodi focuses the dialog's defaultcontrol; say it again in case a
        # relabel followed a focus change.
        self._window.setFocusId(SKIP_BUTTON)

    def hide(self):
        """Close the overlay; a no-op when it is not open."""
        window, self._window, self._label_id = self._window, None, None
        if window is not None:
            window.close()

    def take_press(self):
        """True once after the viewer pressed the button."""
        window = self._window
        if window is not None and window.pressed:
            window.pressed = False
            return True
        return False

    def take_dismiss(self):
        """True once after the viewer pressed Back."""
        window = self._window
        if window is not None and window.dismissed:
            window.dismissed = False
            return True
        return False
