"""The user's bandwidth preferences.

The specification asks for two things at once, and they pull in opposite
directions:

* **An adaptive global budget** — the cap should follow what the
  connection can actually do, rather than being a number guessed once
  and forgotten.
* **A manual override** — sometimes the user knows exactly what they
  want, and the application should get out of the way.

So there are two modes, and the user picks one:

* **adaptive** — the cap is worked out from what the transfers have
  actually achieved. A slow link gets a low cap; a fast link is
  allowed to run.
* **manual** — the cap is exactly the number the user typed. Nothing
  adapts it.

The per-provider allocations are a third thing, and they exist under
both modes. Each provider may have its own share of the budget and its
own concurrency limit, and those are the numbers that get *borrowed*
when another provider is idle.

**Why this is a setting and not part of the database.** The same
reason the quick-search field list is: a database rebuild should not
cost the user their preferences, and the settings are ordinary data
that is easy to inspect, back up, and edit by hand.

The file lives in the config directory, as ``bandwidth.json``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


class BandwidthMode(str):
    """The two ways the global cap can be worked out.

    A plain string is used rather than an enum so the JSON stays
    readable and editable.
    """

    #: The cap follows what the transfers have actually achieved.
    ADAPTIVE = "adaptive"

    #: The cap is exactly what the user typed.
    MANUAL = "manual"


#: The rates offered in the settings panel. A list of choices is
#: friendlier than a free-text box, and it cannot be typed wrong.
RATE_CHOICES: tuple[tuple[str, int | None], ...] = (
    ("Unlimited", None),
    ("128 KB/s", 128 * 1024),
    ("512 KB/s", 512 * 1024),
    ("1 MB/s", 1024**2),
    ("2 MB/s", 2 * 1024**2),
    ("5 MB/s", 5 * 1024**2),
    ("10 MB/s", 10 * 1024**2),
    ("20 MB/s", 20 * 1024**2),
    ("50 MB/s", 50 * 1024**2),
    ("100 MB/s", 100 * 1024**2),
)


@dataclass
class ProviderAllocation:
    """What one provider may use of the budget."""

    #: The provider's share of the global budget when uploading.
    upload_bytes_per_second: int | None = None

    #: The provider's share of the global budget when downloading.
    download_bytes_per_second: int | None = None

    #: How many uploads may run against this provider at once.
    max_concurrent_uploads: int | None = None

    #: How many downloads may run against this provider at once.
    max_concurrent_downloads: int | None = None

    def to_dict(self) -> dict:
        return {
            "upload_bytes_per_second": self.upload_bytes_per_second,
            "download_bytes_per_second": self.download_bytes_per_second,
            "max_concurrent_uploads": self.max_concurrent_uploads,
            "max_concurrent_downloads": self.max_concurrent_downloads,
        }

    @staticmethod
    def from_dict(data: dict | None) -> "ProviderAllocation":
        """Read an allocation back, ignoring anything unusable."""
        raw = data if isinstance(data, dict) else {}
        return ProviderAllocation(
            upload_bytes_per_second=_optional_int(raw.get("upload_bytes_per_second")),
            download_bytes_per_second=_optional_int(
                raw.get("download_bytes_per_second")
            ),
            max_concurrent_uploads=_optional_int(raw.get("max_concurrent_uploads")),
            max_concurrent_downloads=_optional_int(
                raw.get("max_concurrent_downloads")
            ),
        )


@dataclass
class BandwidthSettings:
    """Everything the user has said about bandwidth.

    The defaults are deliberately gentle. Adaptive mode with a floor of
    64 KB/s means the first transfer is not throttled into uselessness
    while PAM is still learning what the link can do, and the
    per-provider allocations start out unset, so a provider uses the
    whole budget until the user says otherwise.
    """

    #: Which mode the global cap is worked out in.
    mode: str = BandwidthMode.ADAPTIVE

    #: The manual cap, in bytes per second. ``None`` means unlimited.
    #: Only used in manual mode.
    global_bytes_per_second: int | None = None

    #: How much above the measured rate the adaptive cap is allowed to
    #: sit. 1.0 means "the cap is what the link achieved"; 1.15 allows
    #: a little headroom.
    adaptive_factor: float = 1.0

    #: The adaptive cap never goes below this, so a single slow
    #: transfer cannot throttle the whole archive to a crawl.
    minimum_bytes_per_second: int = 64 * 1024

    #: The per-provider allocations, by provider name.
    providers: dict[str, ProviderAllocation] = field(default_factory=dict)

    # -- the global cap ----------------------------------------------------

    @property
    def is_manual(self) -> bool:
        """True when the user has pinned the cap."""
        return self.mode == BandwidthMode.MANUAL

    @property
    def is_adaptive(self) -> bool:
        """True when the cap follows the measured rate."""
        return self.mode == BandwidthMode.ADAPTIVE

    def set_mode(self, mode: str) -> None:
        """Choose between adaptive and manual."""
        if mode not in (BandwidthMode.ADAPTIVE, BandwidthMode.MANUAL):
            raise ValueError(f"Not a bandwidth mode: {mode!r}")
        self.mode = mode

    def set_global_limit(self, bytes_per_second: int | None) -> None:
        """Pin the global cap. ``None`` means unlimited."""
        if bytes_per_second is not None and bytes_per_second < 0:
            raise ValueError("A bandwidth limit cannot be negative")
        self.global_bytes_per_second = bytes_per_second

    # -- the per-provider allocations --------------------------------------

    def provider_allocation(self, provider: str) -> ProviderAllocation:
        """One provider's allocation, or the defaults when it has none."""
        return self.providers.get(provider, ProviderAllocation())

    def set_provider_allocation(
        self, provider: str, allocation: ProviderAllocation
    ) -> None:
        """Set one provider's allocation."""
        self.providers[provider] = allocation

    def provider_names(self) -> list[str]:
        """Every provider that has an allocation."""
        return list(self.providers)

    # -- serialising -------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "mode": self.mode,
            "global_bytes_per_second": self.global_bytes_per_second,
            "adaptive_factor": self.adaptive_factor,
            "minimum_bytes_per_second": self.minimum_bytes_per_second,
            "providers": {
                name: allocation.to_dict()
                for name, allocation in self.providers.items()
            },
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @staticmethod
    def from_dict(data: dict | None) -> "BandwidthSettings":
        """Read the settings back.

        An unreadable or incomplete file falls back to the defaults
        rather than to "no bandwidth at all", because a setting that
        silently turns every limit off is worse than one that is
        merely not what the user wanted.
        """
        if not isinstance(data, dict):
            return BandwidthSettings()

        mode = data.get("mode", BandwidthMode.ADAPTIVE)
        if mode not in (BandwidthMode.ADAPTIVE, BandwidthMode.MANUAL):
            mode = BandwidthMode.ADAPTIVE

        try:
            factor = float(data.get("adaptive_factor", 1.0))
        except (TypeError, ValueError):
            factor = 1.0
        if factor <= 0:
            factor = 1.0

        raw_providers = data.get("providers")
        providers: dict[str, ProviderAllocation] = {}
        if isinstance(raw_providers, dict):
            for name, entry in raw_providers.items():
                if name:
                    providers[str(name)] = ProviderAllocation.from_dict(entry)

        return BandwidthSettings(
            mode=mode,
            global_bytes_per_second=_optional_int(data.get("global_bytes_per_second")),
            adaptive_factor=factor,
            minimum_bytes_per_second=(
                _optional_int(data.get("minimum_bytes_per_second")) or 64 * 1024
            ),
            providers=providers,
        )

    @staticmethod
    def from_json(text: str) -> "BandwidthSettings":
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return BandwidthSettings()
        return BandwidthSettings.from_dict(data)


class BandwidthStore:
    """Reads and writes the bandwidth settings.

    The file lives in the config directory next to the rest of the
    settings. Settings persist on change rather than on exit, because a
    user who changes a preference and then closes the application has
    every reason to expect it to have stuck.
    """

    def __init__(self, config_dir: Path | str | None = None):
        self._config_dir = Path(config_dir) if config_dir else None
        self._settings: BandwidthSettings | None = None

    def path(self) -> Path:
        """Where the settings are stored."""
        if self._config_dir is not None:
            return self._config_dir / "bandwidth.json"
        from pam.config import AppConfig

        return AppConfig.load().config_path.parent / "bandwidth.json"

    def load(self) -> BandwidthSettings:
        """Read the settings, falling back to the defaults."""
        path = self.path()
        if not path.exists():
            self._settings = BandwidthSettings()
            return self._settings
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("Could not read %s; using the default bandwidth settings", path)
            self._settings = BandwidthSettings()
            return self._settings
        self._settings = BandwidthSettings.from_json(text)
        return self._settings

    def save(self, settings: BandwidthSettings) -> None:
        """Write the settings immediately."""
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(settings.to_json() + "\n", encoding="utf-8")
        self._settings = settings

    @property
    def settings(self) -> BandwidthSettings:
        """The settings, loaded on first use."""
        if self._settings is None:
            self._settings = self.load()
        return self._settings


def _optional_int(value: object) -> int | None:
    """Read an integer, treating anything unusable as "not set"."""
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None
