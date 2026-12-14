"""The user's settings, as values.

The specification fixes four of the agreed defaults, and this module is
where they are written down so that the rest of the application never
has to repeat them:

============  ==========================
Setting       Default
============  ==========================
Appearance    System
Grid density  Adaptive
Notifications Important notifications only
Batch finish  Summary
============  ==========================

Every value is an **enum**, not a bare string. A bare string invites
typos — a misspelled theme name silently does nothing — while an enum
refuses to hold a value that was never meant.

**Why a dataclass and not a bag of globals.** The settings are a single
coherent thing the user thinks of as "how PAM behaves". Keeping them in
one object means the UI can show all of them, the store can save all of
them, and a change can be made and written in one step.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Appearance(str, enum.Enum):
    """How the application looks."""

    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"

    @property
    def label(self) -> str:
        return {
            Appearance.SYSTEM: "System",
            Appearance.LIGHT: "Light",
            Appearance.DARK: "Dark",
        }[self]

    @classmethod
    def parse(cls, value: object, fallback: "Appearance | None" = None) -> "Appearance":
        """Read an appearance from a stored value, falling back safely."""
        default = fallback or cls.SYSTEM
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for member in cls:
            if member.value == text:
                return member
        return default


class GridDensity(str, enum.Enum):
    """How tightly the thumbnail grid is packed."""

    ADAPTIVE = "adaptive"
    COMPACT = "compact"
    COMFORTABLE = "comfortable"

    @property
    def label(self) -> str:
        return {
            GridDensity.ADAPTIVE: "Adaptive",
            GridDensity.COMPACT: "Compact",
            GridDensity.COMFORTABLE: "Comfortable",
        }[self]

    @classmethod
    def parse(cls, value: object, fallback: "GridDensity | None" = None) -> "GridDensity":
        default = fallback or cls.ADAPTIVE
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for member in cls:
            if member.value == text:
                return member
        return default


class NotificationLevel(str, enum.Enum):
    """When PAM speaks up on the desktop."""

    ALL = "all"
    IMPORTANT_ONLY = "important_only"
    NONE = "none"

    @property
    def label(self) -> str:
        return {
            NotificationLevel.ALL: "All notifications",
            NotificationLevel.IMPORTANT_ONLY: "Important notifications only",
            NotificationLevel.NONE: "No notifications",
        }[self]

    @classmethod
    def parse(cls, value: object, fallback: "NotificationLevel | None" = None) -> "NotificationLevel":
        default = fallback or cls.IMPORTANT_ONLY
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for member in cls:
            if member.value == text:
                return member
        return default


class BatchCompletion(str, enum.Enum):
    """What is said when a batch of work finishes."""

    SUMMARY = "summary"
    DETAILED = "detailed"
    NONE = "none"

    @property
    def label(self) -> str:
        return {
            BatchCompletion.SUMMARY: "Summary",
            BatchCompletion.DETAILED: "Detailed",
            BatchCompletion.NONE: "Nothing",
        }[self]

    @classmethod
    def parse(cls, value: object, fallback: "BatchCompletion | None" = None) -> "BatchCompletion":
        default = fallback or cls.SUMMARY
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for member in cls:
            if member.value == text:
                return member
        return default


#: The share of the machine's CPU threads the workers use when the user
#: has not said otherwise. The specification calls for 70%.
DEFAULT_WORKER_FRACTION = 0.70


@dataclass
class AppSettings:
    """Every setting PAM has, in one place."""

    appearance: Appearance = Appearance.SYSTEM
    grid_density: GridDensity = GridDensity.ADAPTIVE
    notifications: NotificationLevel = NotificationLevel.IMPORTANT_ONLY
    batch_completion: BatchCompletion = BatchCompletion.SUMMARY

    #: An explicit worker-thread count. ``None`` means "work it out from
    #: the machine", which is the 70% default.
    worker_thread_limit: int | None = None

    #: The share of the CPU threads to use when the limit is automatic.
    worker_fraction: float = DEFAULT_WORKER_FRACTION

    def to_dict(self) -> dict:
        """The settings as plain data, ready to be written out."""
        return {
            "version": 1,
            "appearance": self.appearance.value,
            "grid_density": self.grid_density.value,
            "notifications": self.notifications.value,
            "batch_completion": self.batch_completion.value,
            "worker_thread_limit": self.worker_thread_limit,
            "worker_fraction": self.worker_fraction,
        }

    @staticmethod
    def from_dict(data: dict | None) -> "AppSettings":
        """Read the settings back, falling back to the defaults.

        A missing file, an unreadable file, or a file with a value PAM
        does not recognise all end up at the agreed default. A setting
        the user never chose is not an error.
        """
        if not isinstance(data, dict):
            return AppSettings()

        limit = data.get("worker_thread_limit")
        if limit is not None:
            try:
                limit = max(1, int(limit))
            except (TypeError, ValueError):
                limit = None

        fraction = data.get("worker_fraction", DEFAULT_WORKER_FRACTION)
        try:
            fraction = float(fraction)
        except (TypeError, ValueError):
            fraction = DEFAULT_WORKER_FRACTION
        if not 0.0 < fraction <= 1.0:
            fraction = DEFAULT_WORKER_FRACTION

        return AppSettings(
            appearance=Appearance.parse(data.get("appearance")),
            grid_density=GridDensity.parse(data.get("grid_density")),
            notifications=NotificationLevel.parse(data.get("notifications")),
            batch_completion=BatchCompletion.parse(data.get("batch_completion")),
            worker_thread_limit=limit,
            worker_fraction=fraction,
        )

    def copy(self) -> "AppSettings":
        """An independent copy of these settings."""
        return AppSettings.from_dict(self.to_dict())


__all__ = [
    "AppSettings",
    "Appearance",
    "BatchCompletion",
    "DEFAULT_WORKER_FRACTION",
    "GridDensity",
    "NotificationLevel",
]
