"""The settings UI: the panels that let the user configure PAM.

The settings screen is one place. It is reachable from every section —
see :class:`pam.ui.settings.panel.SettingsDialog` — so a user never has
to hunt through the navigation for a preference.
"""

from __future__ import annotations

from pam.ui.settings.panel import SettingsDialog, SettingsPanel

__all__ = ["SettingsDialog", "SettingsPanel"]
