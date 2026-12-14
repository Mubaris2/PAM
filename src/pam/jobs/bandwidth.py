"""The adaptive global bandwidth budget.

The specification asks for a global internet budget that *adapts* — that
follows what the connection can actually do — while still allowing a
manual override, per-provider allocations, and borrowing between
providers.

This module is the part that makes the cap adaptive and that watches
what the transfers are really doing.

**How the adaptive cap works.** Every transfer reports how many bytes it
moved and how long it took. The manager keeps those samples and works
out the rate the link has actually achieved. The cap is then that rate,
times a factor the user controls, but never below a floor. So a fast
link is allowed to run at full speed, and a slow link is not asked to
carry more than it can.

**Why the floor matters.** Without one, a single transfer that happened
to be slow would drag the cap down, and the next transfer would be
throttled to that slow rate, and the next would be slower still. The
feedback loop would lock the archive at whatever speed it happened to
start at. The floor stops that.

**Why the manual override wins.** When the user types a number, that
number is the cap. There is no cleverness in it and no adaptation: the
user said what they wanted. Adaptive mode is for the times when they
do not know or do not care.

**What is measured.** Bytes moved and time taken, per provider. The
manager does not read the network interface: the figures come from the
transfers themselves, because they are the ones that matter — a
transfer that is slow because the provider is slow should not make
PAM think the connection is slow.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from dataclasses import dataclass, field

from pam.storage.cloud.bandwidth import (
    BandwidthBudget,
    ProviderLimits,
    TransferDirection,
    format_rate,
)

logger = logging.getLogger(__name__)


class BudgetMode(str, enum.Enum):
    """How the global cap is worked out."""

    #: The cap follows what the transfers have actually achieved.
    ADAPTIVE = "adaptive"

    #: The cap is exactly what the user typed.
    MANUAL = "manual"


@dataclass
class TransferSample:
    """One measurement of a transfer."""

    provider: str
    direction: TransferDirection
    bytes_moved: int
    seconds: float

    @property
    def bytes_per_second(self) -> float:
        """The rate this transfer achieved."""
        if self.seconds <= 0:
            return 0.0
        return self.bytes_moved / self.seconds


@dataclass
class ProviderUsage:
    """What one provider has been doing."""

    #: The bytes moved, in total.
    total_bytes: int = 0
    #: The time spent moving them.
    total_seconds: float = 0.0
    #: The number of transfers completed.
    transfers: int = 0
    #: The fastest rate seen, which is the best evidence of what the
    #: link can actually do.
    peak_bytes_per_second: float = 0.0

    @property
    def average_bytes_per_second(self) -> float:
        """The average rate over every transfer."""
        if self.total_seconds <= 0:
            return 0.0
        return self.total_bytes / self.total_seconds

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.transfers == 0:
            return "No transfers yet."
        return (
            f"{self.transfers} transfer(s), "
            f"{format_rate(int(self.average_bytes_per_second))} on average, "
            f"{format_rate(int(self.peak_bytes_per_second))} at best."
        )


class BandwidthManager:
    """The global budget, the measurements, and the cap they imply.

    This is the object the rest of the application talks to. It owns a
    :class:`~pam.storage.cloud.bandwidth.BandwidthBudget` — the thing
    that computes each provider's effective limit — and adds the two
    things the budget does not do: it watches what the transfers are
    achieving, and it decides what the global cap should be.

    The cap is **never** higher than the manual limit when there is
    one, in either mode. Adaptive mode may lower a manual limit if the
    link cannot sustain it, but it may never raise it.
    """

    def __init__(
        self,
        budget: BandwidthBudget | None = None,
        mode: BudgetMode = BudgetMode.ADAPTIVE,
        manual_bytes_per_second: int | None = None,
        adaptive_factor: float = 1.0,
        minimum_bytes_per_second: int = 64 * 1024,
        clock=time.monotonic,
    ):
        self.budget = budget or BandwidthBudget()
        self.mode = mode
        self.manual_bytes_per_second = manual_bytes_per_second
        self.adaptive_factor = max(0.1, float(adaptive_factor))
        self.minimum_bytes_per_second = max(0, int(minimum_bytes_per_second))
        self._clock = clock

        self._usage: dict[tuple[str, TransferDirection], ProviderUsage] = {}
        self._lock = threading.Lock()
        self._last_cap: int | None = None

    # -- the mode and the override -----------------------------------------

    def set_mode(self, mode: BudgetMode | str) -> None:
        """Choose between adaptive and manual."""
        self.mode = BudgetMode(mode)
        self._apply_cap()

    def set_manual_limit(self, bytes_per_second: int | None) -> None:
        """Pin the global cap. ``None`` means unlimited."""
        if bytes_per_second is not None and bytes_per_second < 0:
            raise ValueError("A bandwidth limit cannot be negative")
        self.manual_bytes_per_second = bytes_per_second
        self._apply_cap()

    def set_adaptive_factor(self, factor: float) -> None:
        """Set how far above the measured rate the cap may sit."""
        if factor <= 0:
            raise ValueError("The adaptive factor must be positive")
        self.adaptive_factor = float(factor)
        self._apply_cap()

    def set_minimum(self, bytes_per_second: int) -> None:
        """Set the floor the adaptive cap never goes below."""
        self.minimum_bytes_per_second = max(0, int(bytes_per_second))
        self._apply_cap()

    # -- watching what the transfers do -------------------------------------

    def record(
        self,
        provider: str,
        bytes_moved: int,
        seconds: float,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> TransferSample:
        """Record what one transfer achieved.

        The measurement is kept even when the transfer failed, because a
        failed transfer that moved some bytes still says something about
        the link, and a transfer that moved nothing says the provider is
        slow rather than that the connection is.
        """
        sample = TransferSample(
            provider=provider,
            direction=direction,
            bytes_moved=max(0, int(bytes_moved)),
            seconds=max(0.0, float(seconds)),
        )

        with self._lock:
            key = (provider, direction)
            usage = self._usage.setdefault(key, ProviderUsage())
            usage.total_bytes += sample.bytes_moved
            usage.total_seconds += sample.seconds
            usage.transfers += 1
            usage.peak_bytes_per_second = max(
                usage.peak_bytes_per_second, sample.bytes_per_second
            )

        self._apply_cap()
        return sample

    def usage(self, provider: str | None = None) -> ProviderUsage:
        """What one provider (or all of them together) has been doing."""
        with self._lock:
            if provider is not None:
                merged = ProviderUsage()
                for (name, _direction), entry in self._usage.items():
                    if name != provider:
                        continue
                    merged.total_bytes += entry.total_bytes
                    merged.total_seconds += entry.total_seconds
                    merged.transfers += entry.transfers
                    merged.peak_bytes_per_second = max(
                        merged.peak_bytes_per_second, entry.peak_bytes_per_second
                    )
                return merged

            merged = ProviderUsage()
            for entry in self._usage.values():
                merged.total_bytes += entry.total_bytes
                merged.total_seconds += entry.total_seconds
                merged.transfers += entry.transfers
                merged.peak_bytes_per_second = max(
                    merged.peak_bytes_per_second, entry.peak_bytes_per_second
                )
            return merged

    def reset_usage(self) -> None:
        """Forget the measurements, so the cap is worked out afresh."""
        with self._lock:
            self._usage.clear()
        self._apply_cap()

    # -- the cap ------------------------------------------------------------

    def measured_bytes_per_second(self) -> float:
        """The rate the link has actually achieved.

        The **peak** is used rather than the average. The peak is the
        best evidence of what the link can do; an average is dragged
        down by the one slow provider, and throttling the whole archive
        because one provider is having a bad day would be wrong.
        """
        with self._lock:
            if not self._usage:
                return 0.0
            return max(entry.peak_bytes_per_second for entry in self._usage.values())

    def effective_global_limit(self) -> int | None:
        """The global cap in force right now, in bytes per second.

        ``None`` means unlimited.
        """
        if self.mode is BudgetMode.MANUAL:
            return self.manual_bytes_per_second

        measured = self.measured_bytes_per_second()
        if measured <= 0:
            # Nothing has been measured yet, so the floor is used. The
            # first transfer is then throttled to something gentle
            # rather than being allowed to saturate an unknown link.
            return self.minimum_bytes_per_second or None

        cap = int(measured * self.adaptive_factor)
        cap = max(cap, self.minimum_bytes_per_second)

        if self.manual_bytes_per_second is not None:
            # A manual limit is a ceiling the adaptive cap may not
            # exceed. The user may have set it because the connection
            # has a limit the application cannot see.
            cap = min(cap, self.manual_bytes_per_second)

        return cap or None

    def _apply_cap(self) -> None:
        """Push the cap into the budget that computes the limits."""
        limit = self.effective_global_limit()
        self.budget.set_global_limit(limit)
        self._last_cap = limit

    def apply_settings(self, settings) -> None:
        """Apply a :class:`~pam.settings.bandwidth.BandwidthSettings`.

        This is how the settings panel and the manager are kept in step
        without either one having to know about the other's internals.
        """
        from pam.settings.bandwidth import BandwidthMode

        mode = (
            BandwidthMode.MANUAL
            if settings.mode == BandwidthMode.MANUAL
            else BandwidthMode.ADAPTIVE
        )
        self.mode = BudgetMode(mode)
        self.manual_bytes_per_second = settings.global_bytes_per_second
        self.adaptive_factor = max(0.1, float(settings.adaptive_factor))
        self.minimum_bytes_per_second = max(0, int(settings.minimum_bytes_per_second))

        for name, allocation in settings.providers.items():
            self.budget.set_provider_limits(
                name,
                ProviderLimits(
                    upload_bytes_per_second=allocation.upload_bytes_per_second,
                    download_bytes_per_second=allocation.download_bytes_per_second,
                    max_concurrent_uploads=allocation.max_concurrent_uploads,
                    max_concurrent_downloads=allocation.max_concurrent_downloads,
                ),
            )

        self._apply_cap()

    # -- using the budget ----------------------------------------------------

    def provider_limit(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> int | None:
        """What one provider may use right now, in bytes per second."""
        return self.budget.effective_limit(provider, direction)

    def concurrency_limit(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> int | None:
        """How many transfers may run against a provider at once."""
        return self.budget.concurrency_limit(provider, direction)

    def mark_active(self, provider: str) -> None:
        """Record that a provider has work running against it."""
        self.budget.mark_active(provider)

    def mark_idle(self, provider: str) -> None:
        """Record that a provider has no work running."""
        self.budget.mark_idle(provider)

    def active_providers(self) -> set[str]:
        """The providers with work running."""
        return set(self.budget.active)

    def summary(self) -> str:
        """A sentence the user can read about the budget."""
        limit = self.effective_global_limit()
        mode = "manual" if self.mode is BudgetMode.MANUAL else "adaptive"
        text = f"The global limit is {format_rate(limit)} ({mode})."
        active = self.active_providers()
        if active:
            text += " Active: " + ", ".join(sorted(active)) + "."
        else:
            text += " Nothing is transferring."
        return text

    def report(self) -> dict:
        """The budget as plain data, for a report or the UI."""
        return {
            "mode": self.mode.value,
            "global_bytes_per_second": self.effective_global_limit(),
            "manual_bytes_per_second": self.manual_bytes_per_second,
            "adaptive_factor": self.adaptive_factor,
            "minimum_bytes_per_second": self.minimum_bytes_per_second,
            "measured_bytes_per_second": int(self.measured_bytes_per_second()),
            "active_providers": sorted(self.active_providers()),
            "providers": {
                name: {
                    "upload_bytes_per_second": limits.upload_bytes_per_second,
                    "download_bytes_per_second": limits.download_bytes_per_second,
                    "max_concurrent_uploads": limits.max_concurrent_uploads,
                    "max_concurrent_downloads": limits.max_concurrent_downloads,
                    "effective_bytes_per_second": self.budget.effective_limit(name),
                }
                for name, limits in self.budget.providers.items()
            },
        }
