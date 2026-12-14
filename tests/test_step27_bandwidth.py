"""Step 27: the adaptive global bandwidth budget."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pam.jobs.bandwidth import (  # noqa: E402
    BandwidthManager,
    BudgetMode,
    ProviderUsage,
)
from pam.settings.bandwidth import (  # noqa: E402
    BandwidthMode as SettingsMode,
    BandwidthSettings,
    BandwidthStore,
    ProviderAllocation,
)
from pam.storage.cloud.bandwidth import (  # noqa: E402
    BandwidthBudget,
    ProviderLimits,
    TransferDirection,
    format_rate,
)


# -- the settings ------------------------------------------------------------


def test_the_settings_round_trip(tmp_path):
    store = BandwidthStore(tmp_path)
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    settings.set_provider_allocation(
        "gdrive", ProviderAllocation(upload_bytes_per_second=1024**2)
    )
    store.save(settings)

    reloaded = BandwidthStore(tmp_path).load()
    assert reloaded.mode == SettingsMode.MANUAL
    assert reloaded.global_bytes_per_second == 2 * 1024**2
    assert reloaded.provider_allocation("gdrive").upload_bytes_per_second == 1024**2


def test_the_settings_are_written_to_the_config_directory(tmp_path):
    store = BandwidthStore(tmp_path)
    store.save(BandwidthSettings())
    assert store.path() == tmp_path / "bandwidth.json"
    assert store.path().exists()


def test_an_unreadable_settings_file_falls_back_to_the_defaults(tmp_path):
    path = tmp_path / "bandwidth.json"
    path.write_text("this is not json", encoding="utf-8")

    settings = BandwidthStore(tmp_path).load()

    # The fallback is the defaults, not "no limits at all".
    assert settings.mode == SettingsMode.ADAPTIVE
    assert settings.global_bytes_per_second is None


def test_a_missing_settings_file_falls_back_to_the_defaults(tmp_path):
    settings = BandwidthStore(tmp_path).load()
    assert settings.mode == SettingsMode.ADAPTIVE


def test_an_unknown_mode_falls_back_to_adaptive(tmp_path):
    path = tmp_path / "bandwidth.json"
    path.write_text('{"mode": "nonsense"}', encoding="utf-8")
    assert BandwidthStore(tmp_path).load().mode == SettingsMode.ADAPTIVE


def test_a_negative_limit_is_refused():
    settings = BandwidthSettings()
    with pytest.raises(ValueError):
        settings.set_global_limit(-1)


def test_an_unknown_mode_is_refused():
    settings = BandwidthSettings()
    with pytest.raises(ValueError):
        settings.set_mode("nonsense")


# -- the adaptive cap --------------------------------------------------------


def test_the_adaptive_cap_starts_at_the_floor():
    manager = BandwidthManager(minimum_bytes_per_second=64 * 1024)
    assert manager.effective_global_limit() == 64 * 1024


def test_the_adaptive_cap_follows_the_measured_speed():
    manager = BandwidthManager(minimum_bytes_per_second=1024)
    # A transfer that moved 1 MB in one second.
    manager.record("gdrive", 1024**2, 1.0)

    assert manager.effective_global_limit() == 1024**2


def test_the_adaptive_factor_gives_headroom():
    manager = BandwidthManager(adaptive_factor=1.5, minimum_bytes_per_second=1024)
    manager.record("gdrive", 1024**2, 1.0)

    assert manager.effective_global_limit() == int(1.5 * 1024**2)


def test_the_adaptive_cap_never_goes_below_the_floor():
    manager = BandwidthManager(minimum_bytes_per_second=1024 * 1024)
    # A very slow transfer.
    manager.record("gdrive", 1000, 10.0)

    assert manager.effective_global_limit() == 1024 * 1024


def test_the_manual_limit_is_the_cap():
    manager = BandwidthManager(mode=BudgetMode.MANUAL, manual_bytes_per_second=500 * 1024)
    manager.record("gdrive", 10 * 1024**2, 1.0)

    # The link could do 10 MB/s, but the user said 500 KB/s.
    assert manager.effective_global_limit() == 500 * 1024


def test_the_adaptive_cap_never_exceeds_the_manual_ceiling():
    manager = BandwidthManager(
        mode=BudgetMode.ADAPTIVE, manual_bytes_per_second=500 * 1024
    )
    manager.record("gdrive", 10 * 1024**2, 1.0)

    assert manager.effective_global_limit() == 500 * 1024


def test_the_cap_is_cleared_when_the_mode_changes_to_manual():
    manager = BandwidthManager(mode=BudgetMode.ADAPTIVE)
    manager.record("gdrive", 1024**2, 1.0)
    manager.set_mode(BudgetMode.MANUAL)
    manager.set_manual_limit(None)

    assert manager.effective_global_limit() is None


def test_forgetting_the_measurements_resets_the_cap():
    manager = BandwidthManager(minimum_bytes_per_second=1024)
    manager.record("gdrive", 1024**2, 1.0)
    assert manager.effective_global_limit() == 1024**2

    manager.reset_usage()
    assert manager.effective_global_limit() == 1024


def test_the_peak_is_used_not_the_average():
    manager = BandwidthManager(minimum_bytes_per_second=1024)
    # A fast transfer, then a very slow one.
    manager.record("gdrive", 10 * 1024**2, 1.0)
    manager.record("gdrive", 1000, 10.0)

    # The slow provider must not drag the whole archive down to its
    # speed; the peak is the best evidence of what the link can do.
    assert manager.effective_global_limit() == 10 * 1024**2


def test_the_usage_is_reported():
    manager = BandwidthManager()
    manager.record("gdrive", 1024**2, 1.0)
    manager.record("gdrive", 1024**2, 1.0)

    usage = manager.usage("gdrive")
    assert usage.transfers == 2
    assert usage.total_bytes == 2 * 1024**2
    assert usage.average_bytes_per_second == 1024**2
    assert "2 transfer(s)" in usage.describe()


def test_the_usage_of_an_unknown_provider_is_empty():
    manager = BandwidthManager()
    assert manager.usage("nobody").transfers == 0


# -- borrowing ---------------------------------------------------------------


def test_an_idle_providers_allocation_is_borrowed():
    budget = BandwidthBudget()
    budget.set_global_limit(10 * 1024**2)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=4 * 1024**2))

    manager = BandwidthManager(budget=budget)
    manager.mark_active("a")

    # B is idle, so its 4 MB/s is available to A, and the total stays
    # within the 10 MB/s cap.
    assert manager.provider_limit("a") == 10 * 1024**2


def test_two_active_providers_share_the_cap():
    budget = BandwidthBudget()
    budget.set_global_limit(10 * 1024**2)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=6 * 1024**2))

    manager = BandwidthManager(budget=budget)
    manager.mark_active("a")
    manager.mark_active("b")

    limit_a = manager.provider_limit("a")
    limit_b = manager.provider_limit("b")
    assert limit_a + limit_b <= 10 * 1024**2


def test_the_global_cap_is_respected_by_several_uploads():
    """The done-when check: several uploads never exceed the cap."""
    budget = BandwidthBudget()
    budget.set_global_limit(10 * 1024**2)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=6 * 1024**2))

    manager = BandwidthManager(budget=budget)
    manager.mark_active("a")
    manager.mark_active("b")

    total = manager.provider_limit("a") + manager.provider_limit("b")
    assert total <= 10 * 1024**2


def test_the_concurrency_limit_is_per_provider():
    budget = BandwidthBudget()
    budget.set_provider_limits(
        "a", ProviderLimits(max_concurrent_uploads=2, max_concurrent_downloads=1)
    )
    manager = BandwidthManager(budget=budget)
    assert manager.concurrency_limit("a", TransferDirection.UPLOAD) == 2
    assert manager.concurrency_limit("a", TransferDirection.DOWNLOAD) == 1


# -- applying the settings --------------------------------------------------


def test_the_settings_are_applied_to_the_manager():
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    settings.set_provider_allocation(
        "gdrive", ProviderAllocation(upload_bytes_per_second=1024**2)
    )

    manager = BandwidthManager()
    manager.apply_settings(settings)

    assert manager.mode is BudgetMode.MANUAL
    assert manager.effective_global_limit() == 2 * 1024**2
    assert manager.budget.provider_limits("gdrive").upload_bytes_per_second == 1024**2


def test_the_settings_reach_the_rclone_arguments():
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    settings.set_provider_allocation(
        "gdrive", ProviderAllocation(upload_bytes_per_second=512 * 1024)
    )

    manager = BandwidthManager()
    manager.apply_settings(settings)
    manager.mark_active("gdrive")

    args = manager.budget.rclone_bandwidth_args("gdrive")
    assert args[0] == "--bwlimit"
    assert args[1].endswith("K")


def test_the_report_says_what_is_going_on():
    manager = BandwidthManager()
    manager.record("gdrive", 1024**2, 1.0)
    manager.mark_active("gdrive")

    report = manager.report()
    assert report["mode"] == "adaptive"
    assert report["measured_bytes_per_second"] == 1024**2
    assert report["active_providers"] == ["gdrive"]
    assert "global limit" in manager.summary()
