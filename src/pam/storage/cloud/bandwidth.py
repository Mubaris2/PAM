"""Bandwidth limits for cloud transfers.

This module is about one thing: **not using more of the user's internet
connection than they agreed to.** A photo archive that quietly uploads
at full speed will saturate a hotel's wifi, or a family's connection
while someone is on a video call.

Three limits are in play, and they compose:

* **A global cap** — the total speed all cloud transfers together may
  use. Step 27 adds the adaptive version of this; the value here is the
  manual override, which is what the user sets.
* **A per-provider allocation** — each provider's share of the global
  budget. Two providers at 6 MB/s each share a 10 MB/s budget.
* **A per-provider concurrency limit** — how many transfers to that
  provider may run at once. A provider that throttles badly when ten
  files go at once does better with two.

The interesting rule is **borrowing**. A provider that is idle should
not hold its allocation hostage: if provider A is sleeping and provider
B is uploading, B may borrow A's share — but only up to the global cap.
The global cap is never exceeded, because it is the user's actual
connection and the only number they truly care about.

**Units.** Limits are bytes per second, because that is what the tools
that enforce them (rclone, cgroups) want. The UI can say whatever it
likes; the conversion happens here.
"""

from __future__ import annotations

import enum
import logging
import threading
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


class TransferDirection(str, enum.Enum):
    """Which way the bytes are going."""

    UPLOAD = "upload"
    DOWNLOAD = "download"


@dataclass
class ProviderLimits:
    """The limits that apply to one provider.

    A limit of ``None`` means "no limit of this kind". The global cap
    still applies, because the global cap is the user's connection and
    nothing overrides it.
    """

    #: The provider's share of the global budget, in bytes per second.
    upload_bytes_per_second: int | None = None
    download_bytes_per_second: int | None = None
    #: How many transfers may run at once against this provider.
    max_concurrent_uploads: int | None = None
    max_concurrent_downloads: int | None = None

    def limit_for(self, direction: TransferDirection) -> int | None:
        """The byte-per-second limit for one direction."""
        if direction is TransferDirection.UPLOAD:
            return self.upload_bytes_per_second
        return self.download_bytes_per_second

    def concurrency_for(self, direction: TransferDirection) -> int | None:
        """The concurrency limit for one direction."""
        if direction is TransferDirection.UPLOAD:
            return self.max_concurrent_uploads
        return self.max_concurrent_downloads


@dataclass
class BandwidthBudget:
    """The global budget and the per-provider allocations.

    The budget is deliberately simple: a number, or ``None`` for "no
    cap". Everything else in this module asks the budget what a given
    provider may use right now.
    """

    #: The total speed all transfers together may use, in bytes/second.
    global_bytes_per_second: int | None = None
    #: The per-provider allocations.
    providers: dict[str, ProviderLimits] = field(default_factory=dict)
    #: Which providers currently have work running against them.
    active: set[str] = field(default_factory=set)
    #: A lock, so the budget can be read and written from several
    #: worker threads at once.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # -- setting the budget ----------------------------------------------

    def set_global_limit(self, bytes_per_second: int | None) -> None:
        """Set the global cap. ``None`` means no cap."""
        if bytes_per_second is not None and bytes_per_second < 0:
            raise ValueError("A bandwidth limit cannot be negative")
        with self._lock:
            self.global_bytes_per_second = bytes_per_second
        logger.info("Global bandwidth limit set to %s", bytes_per_second)

    def set_provider_limits(self, provider: str, limits: ProviderLimits) -> None:
        """Set one provider's allocation."""
        with self._lock:
            self.providers[provider] = limits

    def provider_limits(self, provider: str) -> ProviderLimits:
        """One provider's allocation, or the defaults when it has none."""
        with self._lock:
            return self.providers.get(provider, ProviderLimits())

    # -- what may be used right now --------------------------------------

    def effective_limit(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> int | None:
        """The speed one provider may use right now, in bytes/second.

        This is where borrowing happens.

        A provider's *own* allocation is its base. The allocations of
        providers that are currently **idle** are available to whoever
        is working, because an idle provider is not using its share of
        the connection.

        The total is then held to the global cap. When the claims add up
        to more than the cap, every active provider is scaled down
        proportionally — so two providers each allocated 6 MB/s under a
        10 MB/s cap get 5 MB/s each, and the connection is never used
        beyond what the user allowed.

        The scale is computed from the whole active set, so every
        provider sees the same consistent picture.
        """
        with self._lock:
            global_limit = self.global_bytes_per_second
            own = self.providers.get(provider, ProviderLimits()).limit_for(direction)
            active = set(self.active)
            allocations = dict(self.providers)

        if provider not in active:
            # A provider with no work running is not using anything.
            # Its own allocation is still what it would get. A provider
            # with no allocation of its own falls back to the global cap.
            if own is not None:
                return own
            return global_limit

        if global_limit is None:
            # No global cap, so the provider may use its own share plus
            # whatever the idle providers are not using.
            idle = self._idle_pool(allocations, active, direction)
            return own + idle if own is not None else idle or None

        idle = self._idle_pool(allocations, active, direction)

        # What each active provider would claim if nothing held it back.
        #
        # A provider with no allocation of its own may use the whole
        # global cap — it has no share of its own to be limited by, and
        # the cap is still the ceiling. That is what makes it a
        # *borrower* rather than an unlimited one.
        claims: dict[str, int] = {}
        for name in active:
            base = allocations.get(name, ProviderLimits()).limit_for(direction)
            if base is None:
                base = global_limit if global_limit is not None else idle
            claims[name] = base + idle

        total = sum(claims.values())
        if total <= global_limit:
            claim = claims.get(provider)
            return claim if claim is not None else global_limit

        # The claims do not fit under the cap, so they are scaled down
        # together. The cap is the user's actual connection, and it is
        # never exceeded.
        scale = global_limit / total
        scaled = int(claims.get(provider, 0) * scale)
        return max(1, scaled)

    @staticmethod
    def _idle_pool(
        allocations: dict[str, ProviderLimits],
        active: set[str],
        direction: TransferDirection,
    ) -> int:
        """The allocation the idle providers are not using."""
        pool = 0
        for name, limits in allocations.items():
            if name in active:
                continue
            limit = limits.limit_for(direction)
            if limit is not None:
                pool += limit
        return pool

    def mark_active(self, provider: str) -> None:
        """Record that a provider has work running against it."""
        with self._lock:
            self.active.add(provider)

    def mark_idle(self, provider: str) -> None:
        """Record that a provider has no work running against it."""
        with self._lock:
            self.active.discard(provider)

    def is_active(self, provider: str) -> bool:
        """True when a provider has work running."""
        with self._lock:
            return provider in self.active

    # -- concurrency ------------------------------------------------------

    def concurrency_limit(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> int | None:
        """How many transfers may run against a provider at once."""
        with self._lock:
            return self.providers.get(provider, ProviderLimits()).concurrency_for(
                direction
            )

    # -- rclone arguments -------------------------------------------------

    def rclone_bandwidth_args(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> list[str]:
        """The ``--bwlimit`` argument for an rclone command.

        rclone reads ``--bwlimit`` in **binary units**: a bare number is
        KiB/s and ``1M`` is one mebibyte per second. PAM keeps its own
        limits in bytes per second, so the value is converted and given
        the ``K`` suffix. (Writing the byte count bare would silently
        make the limit a thousand times too small.)
        """
        limit = self.effective_limit(provider, direction)
        if limit is None:
            return []
        # rclone's smallest unit is a kibibyte, so the limit is rounded
        # up to the next whole one. Rounding up keeps the user's limit
        # from being silently lowered.
        kib = -(-limit // 1024)
        return ["--bwlimit", f"{int(kib)}K"]

    def rclone_concurrency_args(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> list[str]:
        """The ``--transfers`` argument for an rclone command."""
        limit = self.concurrency_limit(provider, direction)
        if limit is None:
            return []
        return ["--transfers", str(int(limit))]


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------

#: How many bytes one unit stands for.
UNIT_BYTES = {
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}


def parse_rate(text: str) -> int | None:
    """Read a rate such as ``"10 MB/s"`` as bytes per second.

    ``None`` and an empty string mean "no limit". A bare number is
    taken as bytes per second.
    """
    cleaned = (text or "").strip().lower()
    if not cleaned or cleaned in {"none", "unlimited", "0"}:
        return None

    number = ""
    index = 0
    while index < len(cleaned) and (cleaned[index].isdigit() or cleaned[index] == "."):
        number += cleaned[index]
        index += 1

    if not number:
        raise ValueError(f"Not a rate: {text!r}")

    unit = cleaned[index:].strip().replace(" ", "")
    # Strip the per-second marker, but only from the end and only as a
    # whole word: ``rstrip("bps")`` would eat the "b" out of "mb" and
    # turn "10 MB/s" into "10 M".
    for suffix in ("/s", "ps", "/sec", "per second"):
        if unit.endswith(suffix):
            unit = unit[: -len(suffix)].strip()
            break
    multiplier = UNIT_BYTES.get(unit, 1)
    return int(float(number) * multiplier)


def format_rate(bytes_per_second: int | None) -> str:
    """A rate as something a person can read."""
    if bytes_per_second is None:
        return "unlimited"
    units = ("B/s", "KB/s", "MB/s", "GB/s", "TB/s")
    value = float(bytes_per_second)
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[0]}"
    # The units shown are binary ones, so the number is rounded to one
    # decimal place: 10 000 000 bytes is 9.5 MiB, not 10.0.
    return f"{value:.1f} {units[index]}"
