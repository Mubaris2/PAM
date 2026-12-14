"""Step 26: cloud provider integration through rclone."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pam.db.schema import Database  # noqa: E402
from pam.ingestion.imaging import CommandResult  # noqa: E402
from pam.media.models import LogicalMedia, MediaType  # noqa: E402
from pam.replication.repository import ReplicaRepository  # noqa: E402
from pam.replication.state_machine import ReplicaState  # noqa: E402
from pam.storage.cloud.bandwidth import (  # noqa: E402
    BandwidthBudget,
    ProviderLimits,
    TransferDirection,
    format_rate,
    parse_rate,
)
from pam.storage.cloud.provider_registry import (  # noqa: E402
    CloudProvider,
    ProviderRegistry,
    ProviderState,
)
from pam.storage.cloud.rclone_adapter import (  # noqa: E402
    CloudStatus,
    RcloneAdapter,
)
from pam.storage.cloud.service import (  # noqa: E402
    CloudReplicaStatus,
    CloudStorageService,
)


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def config_dir(tmp_path):
    return tmp_path / "config"


class FakeRunner:
    """A command runner that answers from a script instead of rclone."""

    def __init__(self, responses=None, default=None):
        self.responses = responses or {}
        self.default = default or CommandResult(returncode=0, stdout="")
        self.commands: list[list[str]] = []

    def _answer(self, command: list[str]) -> CommandResult:
        self.commands.append(command)
        for pattern, result in self.responses.items():
            if pattern in command:
                return result
        return self.default

    def run(self, command: list[str], timeout: int | None = None) -> CommandResult:
        return self._answer(command)

    def run_streaming(self, command, timeout=None, on_line=None):
        return self._answer(command)


def make_adapter(responses=None, default=None, budget=None) -> RcloneAdapter:
    """An adapter whose tool is 'installed' and whose runner is fake."""
    adapter = RcloneAdapter(runner=FakeRunner(responses, default), budget=budget)
    adapter.is_available = lambda: True  # type: ignore[method-assign]
    return adapter


def make_media(db, tmp_path, content: bytes = b"photo bytes") -> LogicalMedia:
    """A logical media item with a real file behind it."""
    from pam.media.repository import MediaService

    path = tmp_path / "photo.jpg"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    media, _ = MediaService(db.connect()).register_file(path, digest)
    return media


# -- the bandwidth budget ---------------------------------------------------


def test_the_global_cap_is_respected():
    budget = BandwidthBudget()
    budget.set_global_limit(1000)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=600))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=600))

    budget.mark_active("a")
    budget.mark_active("b")

    # Both are busy and both want 600, but together that is more than
    # the 1000-byte cap, so they are scaled down together. The total
    # never exceeds the cap.
    assert budget.effective_limit("a") == 500
    assert budget.effective_limit("b") == 500
    assert budget.effective_limit("a") + budget.effective_limit("b") <= 1000


def test_an_idle_providers_allocation_is_borrowed():
    budget = BandwidthBudget()
    budget.set_global_limit(1000)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=600))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=600))

    # Only A is busy. B is idle, so its share is available to A.
    budget.mark_active("a")
    assert budget.effective_limit("a") == 1000


def test_borrowing_never_exceeds_the_global_cap():
    budget = BandwidthBudget()
    budget.set_global_limit(1000)
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=600))
    budget.set_provider_limits("b", ProviderLimits(upload_bytes_per_second=600))
    budget.set_provider_limits("c", ProviderLimits(upload_bytes_per_second=600))

    budget.mark_active("a")
    budget.mark_active("b")

    # A and B claim 1200 between them, but the cap is 1000, so C may
    # only reach what is left.
    assert budget.effective_limit("c") <= 1000
    assert budget.effective_limit("a") + budget.effective_limit("b") <= 2000


def test_no_global_cap_means_the_provider_allocation_is_used():
    budget = BandwidthBudget()
    budget.set_provider_limits("a", ProviderLimits(upload_bytes_per_second=500))
    assert budget.effective_limit("a") == 500


def test_a_provider_without_an_allocation_uses_the_global_cap():
    budget = BandwidthBudget()
    budget.set_global_limit(1000)
    assert budget.effective_limit("newcomer") == 1000


def test_the_concurrency_limit_is_per_provider():
    budget = BandwidthBudget()
    budget.set_provider_limits(
        "a", ProviderLimits(max_concurrent_uploads=2, max_concurrent_downloads=1)
    )
    assert budget.concurrency_limit("a", TransferDirection.UPLOAD) == 2
    assert budget.concurrency_limit("a", TransferDirection.DOWNLOAD) == 1
    assert budget.concurrency_limit("b", TransferDirection.UPLOAD) is None


def test_the_rclone_arguments_carry_the_limits():
    budget = BandwidthBudget()
    budget.set_global_limit(2 * 1024**2)
    budget.set_provider_limits(
        "a",
        ProviderLimits(
            upload_bytes_per_second=500 * 1024, max_concurrent_uploads=3
        ),
    )
    args = budget.rclone_bandwidth_args("a") + budget.rclone_concurrency_args("a")
    assert "--bwlimit" in args
    assert "--transfers" in args
    # rclone reads a bare --bwlimit number as KiB/s, so the value is
    # given the K suffix rather than being written as a byte count.
    assert args[args.index("--bwlimit") + 1] == "500K"
    assert args[args.index("--transfers") + 1] == "3"


def test_rates_are_read_and_written():
    assert parse_rate("10 MB/s") == 10 * 1000**2
    assert parse_rate("1 MiB/s") == 1024**2
    assert parse_rate("500") == 500
    assert parse_rate("") is None
    assert parse_rate("unlimited") is None
    assert format_rate(10 * 1024**2) == "10.0 MB/s"
    assert format_rate(None) == "unlimited"


# -- the provider registry --------------------------------------------------


def test_providers_are_saved_and_read_back(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive", backend_type="drive"))

    reloaded = ProviderRegistry(db.connect(), config_dir)
    assert reloaded.names() == ["gdrive"]
    assert reloaded.get("gdrive").backend_type == "drive"


def test_the_provider_limits_are_remembered(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    registry.set_limits("gdrive", ProviderLimits(upload_bytes_per_second=1234))

    reloaded = ProviderRegistry(db.connect(), config_dir)
    assert reloaded.get("gdrive").limits.upload_bytes_per_second == 1234


def test_auto_upload_is_remembered(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    registry.set_auto_upload("gdrive", True)

    reloaded = ProviderRegistry(db.connect(), config_dir)
    assert reloaded.auto_upload_providers()[0].name == "gdrive"


def test_an_unverified_provider_does_not_count(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive", state=ProviderState.CONNECTED))
    assert registry.counts_toward_deletion("gdrive") is False


def test_a_verified_provider_counts(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.set_state("gdrive", ProviderState.VERIFIED)
    assert registry.counts_toward_deletion("gdrive") is True


def test_the_verification_state_lives_in_the_database(db, config_dir):
    """A provider that has not been checked cannot be edited into being
    verified by changing the settings file."""
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.set_state("gdrive", ProviderState.VERIFIED)
    assert registry.counts_toward_deletion("gdrive") is True

    # The settings file is edited by hand.
    path = registry.path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["providers"][0]["state"] = "unknown"
    path.write_text(json.dumps(data), encoding="utf-8")

    # The database still says it was verified, and that is what counts.
    assert ProviderRegistry(db.connect(), config_dir).counts_toward_deletion(
        "gdrive"
    ) is True


def test_a_provider_not_in_the_database_never_counts(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive", state=ProviderState.VERIFIED))
    # It was added to the settings file but never checked.
    assert registry.counts_toward_deletion("gdrive") is False


def test_only_verified_providers_are_listed_as_counting(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.set_state("a", ProviderState.VERIFIED)
    registry.set_state("b", ProviderState.CONNECTED)
    registry.set_state("c", ProviderState.UNREACHABLE)
    assert [p.name for p in registry.verified_providers()] == ["a"]


# -- the rclone adapter -----------------------------------------------------


def test_the_remotes_are_listed():
    adapter = make_adapter(
        {"listremotes": CommandResult(returncode=0, stdout="gdrive:\ndropbox:\n")}
    )
    assert adapter.list_remotes() == ["gdrive", "dropbox"]


def test_a_missing_rclone_is_reported_not_raised():
    adapter = RcloneAdapter(runner=FakeRunner())
    adapter.is_available = lambda: False  # type: ignore[method-assign]
    result = adapter.check_provider("gdrive")
    assert result.status is CloudStatus.UNAVAILABLE
    assert "rclone" in result.detail


def test_the_files_are_listed_as_data():
    entry = {
        "Path": "PAM/Media/photo.jpg",
        "Name": "photo.jpg",
        "Size": 1234,
        "ModTime": "2026-01-01T00:00:00Z",
        "IsDir": False,
        "Hashes": {"sha-256": "abc123"},
    }
    adapter = make_adapter(
        {"lsjson": CommandResult(returncode=0, stdout=json.dumps(entry) + "\n")}
    )
    files = adapter.list_files("gdrive", "PAM/Media")
    assert len(files) == 1
    assert files[0].name == "photo.jpg"
    assert files[0].size == 1234
    assert files[0].sha256 == "abc123"


def test_an_unreachable_provider_is_reported():
    adapter = make_adapter(
        {
            "lsjson": CommandResult(
                returncode=1,
                stderr="Failed to init: drive: couldn't get token",
            )
        }
    )
    result = adapter.check_provider("gdrive")
    assert result.status is CloudStatus.UNREACHABLE
    assert "token" in result.detail


def test_the_capacity_is_read_when_the_provider_reports_it():
    adapter = make_adapter(
        {
            "about": CommandResult(
                returncode=0,
                stdout=json.dumps({"total": 1000, "used": 400, "free": 600}),
            )
        }
    )
    capacity = adapter.capacity("gdrive")
    assert capacity.unknown is False
    assert capacity.total_bytes == 1000
    assert capacity.free_bytes == 600


def test_a_provider_that_does_not_report_capacity_says_so():
    adapter = make_adapter(
        {"about": CommandResult(returncode=1, stderr="command not found")}
    )
    capacity = adapter.capacity("gdrive")
    assert capacity.unknown is True
    assert "does not report" in capacity.describe()


def test_the_remote_hash_is_read():
    adapter = make_adapter(
        {"hashsum": CommandResult(returncode=0, stdout="deadbeef  photo.jpg\n")}
    )
    assert adapter.remote_hash("gdrive", "PAM/Media/photo.jpg") == "deadbeef"


def test_the_upload_carries_the_bandwidth_limits(tmp_path):
    budget = BandwidthBudget()
    budget.set_global_limit(2 * 1024**2)
    budget.set_provider_limits(
        "gdrive",
        ProviderLimits(
            upload_bytes_per_second=500 * 1024, max_concurrent_uploads=2
        ),
    )
    source = tmp_path / "a.jpg"
    source.write_bytes(b"data")
    adapter = make_adapter({"copyto": CommandResult(returncode=0)}, budget=budget)
    adapter.list_files = lambda remote, path="": []  # type: ignore[method-assign]

    adapter.upload(source, "gdrive", "PAM/Media", provider="gdrive")

    command = adapter.runner.commands[-1]
    assert "--bwlimit" in command
    assert command[command.index("--bwlimit") + 1] == "500K"
    assert command[command.index("--transfers") + 1] == "2"


def test_an_upload_never_overwrites_an_existing_remote_file(tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"data")
    adapter = make_adapter({"copyto": CommandResult(returncode=0)})
    adapter.list_files = lambda remote, path="": [  # type: ignore[method-assign]
        type("F", (), {"name": "photo.jpg", "path": "PAM/Media/photo.jpg"})()
    ]

    adapter.upload(source, "gdrive", "PAM/Media", provider="gdrive")

    command = adapter.runner.commands[-1]
    assert "photo (2).jpg" in command[-1]


def test_a_remote_can_be_created_without_a_browser():
    adapter = make_adapter({"config": CommandResult(returncode=0)})
    result = adapter.create_remote("gdrive", "drive", {"client_id": "abc"})
    assert result.ok
    command = adapter.runner.commands[-1]
    assert command[1:5] == ["config", "create", "gdrive", "drive"]
    assert "client_id" in command


# -- the cloud service ------------------------------------------------------


def test_the_provider_list_is_synced_with_rclone(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    adapter = make_adapter({"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")})
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    service.sync_providers()
    assert [p.name for p in registry.list_all()] == ["gdrive"]
    # A provider that has just been found has not been checked.
    assert registry.get("gdrive").state is ProviderState.UNKNOWN


def test_verifying_a_provider_records_it_as_connected(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    adapter = make_adapter({"lsjson": CommandResult(returncode=0, stdout="")})
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    state = service.verify_provider("gdrive")
    assert state is ProviderState.CONNECTED
    # Connected is not verified: reaching the remote says nothing about
    # the integrity of what is on it.
    assert registry.counts_toward_deletion("gdrive") is False


def test_an_unreachable_provider_is_recorded_as_such(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    adapter = make_adapter(
        {"lsjson": CommandResult(returncode=1, stderr="Access denied")}
    )
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    state = service.verify_provider("gdrive")
    assert state is ProviderState.UNREACHABLE
    assert registry.get("gdrive").state is ProviderState.UNREACHABLE


def test_a_cloud_space_is_independent_of_every_local_disk(db, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    adapter = make_adapter()
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    space = service.ensure_storage_space(registry.get("gdrive"))
    assert space.storage_type.value == "cloud"
    # The "cloud:" prefix makes it independent of every local disk, and
    # it never collides with a local device key.
    assert space.independence_key == "cloud:gdrive"
    assert space.independence_key != "local:disk-a"


def test_an_uploaded_copy_is_recorded_and_verified(db, tmp_path, config_dir):
    media = make_media(db, tmp_path)
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))

    digest = media.content_hash
    entry = {
        "Path": "PAM/Media/photo.jpg",
        "Name": "photo.jpg",
        "Size": 11,
        "Hashes": {"sha-256": digest},
    }
    adapter = make_adapter(
        {
            "copyto": CommandResult(returncode=0),
            "lsjson": CommandResult(returncode=0, stdout=json.dumps(entry) + "\n"),
        }
    )
    adapter.list_files = lambda remote, path="": [  # type: ignore[method-assign]
        type(
            "F",
            (),
            {
                "name": "photo.jpg",
                "path": "PAM/Media/photo.jpg",
                "sha256": digest,
                "size": 11,
            },
        )()
    ]
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    result = service.upload_media(media, "gdrive")

    assert result.status is CloudReplicaStatus.VERIFIED
    assert result.counts is True

    replica = ReplicaRepository(db.connect()).list_all()[0]
    assert replica.state is ReplicaState.VERIFIED
    assert replica.storage_id == "gdrive"


def test_a_copy_that_does_not_match_is_not_verified(db, tmp_path, config_dir):
    media = make_media(db, tmp_path)
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))

    adapter = make_adapter({"copyto": CommandResult(returncode=0)})
    adapter.list_files = lambda remote, path="": [  # type: ignore[method-assign]
        type(
            "F",
            (),
            {
                "name": "photo.jpg",
                "path": "PAM/Media/photo.jpg",
                "sha256": "something-else",
                "size": 11,
            },
        )()
    ]
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    result = service.upload_media(media, "gdrive")

    assert result.status is CloudReplicaStatus.CORRUPTED
    assert result.counts is False
    replica = ReplicaRepository(db.connect()).list_all()[0]
    assert replica.state is ReplicaState.CORRUPTED


def test_a_failed_upload_is_recorded_as_failed(db, tmp_path, config_dir):
    media = make_media(db, tmp_path)
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))

    adapter = make_adapter(
        {"copyto": CommandResult(returncode=1, stderr="Access denied")}
    )
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    result = service.upload_media(media, "gdrive")
    assert result.status is CloudReplicaStatus.FAILED
    replica = ReplicaRepository(db.connect()).list_all()[0]
    assert replica.state is ReplicaState.FAILED


def test_the_inventory_shows_where_each_media_exists(db, tmp_path, config_dir):
    media = make_media(db, tmp_path)
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    registry.set_state("gdrive", ProviderState.VERIFIED)

    # A replica may only exist for a registered storage space, so the
    # cloud space and a local space are registered first.
    from pam.storage.local import StorageRegistry
    from pam.storage.models import DetectedStorage, StorageType

    spaces = StorageRegistry(db.connect())
    spaces.register(
        DetectedStorage(
            storage_id="gdrive",
            display_name="gdrive",
            storage_type=StorageType.CLOUD,
            physical_device_id=None,
            mount_path=None,
        )
    )
    spaces.register(
        DetectedStorage(
            storage_id="fs:local",
            display_name="local disk",
            storage_type=StorageType.LOCAL,
            physical_device_id="disk-a",
            mount_path="/mnt/disk",
        )
    )

    repository = ReplicaRepository(db.connect())
    repository.create(media.media_id, "gdrive", "gdrive:PAM/Media/photo.jpg",
                      ReplicaState.VERIFIED)
    repository.create(media.media_id, "fs:local", "/mnt/disk/photo.jpg",
                      ReplicaState.VERIFIED)

    service = CloudStorageService(
        db.connect(), adapter=make_adapter(), providers=registry
    )
    entries = service.inventory()
    assert len(entries) == 1
    assert entries[0].providers == ["gdrive"]
    assert entries[0].local_spaces == ["fs:local"]
    assert entries[0].copies == 2


def test_an_unverified_provider_is_not_in_the_inventory(db, tmp_path, config_dir):
    """A copy on an unverified provider does not count as a copy."""
    media = make_media(db, tmp_path)
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive", state=ProviderState.CONNECTED))

    from pam.storage.local import StorageRegistry
    from pam.storage.models import DetectedStorage, StorageType

    StorageRegistry(db.connect()).register(
        DetectedStorage(
            storage_id="gdrive",
            display_name="gdrive",
            storage_type=StorageType.CLOUD,
            physical_device_id=None,
            mount_path=None,
        )
    )

    repository = ReplicaRepository(db.connect())
    repository.create(media.media_id, "gdrive", "gdrive:PAM/Media/photo.jpg",
                      ReplicaState.VERIFIED)

    service = CloudStorageService(
        db.connect(), adapter=make_adapter(), providers=registry
    )
    entries = service.inventory()
    assert entries[0].providers == []
    assert entries[0].copies == 0


def test_automatic_upload_only_uses_configured_providers(db, tmp_path, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive"))
    registry.add(CloudProvider(name="dropbox"))
    registry.set_auto_upload("gdrive", True)

    service = CloudStorageService(
        db.connect(), adapter=make_adapter(), providers=registry
    )
    assert [p.name for p in service.auto_upload_targets()] == ["gdrive"]


def test_automatic_upload_skips_an_unreachable_provider(db, tmp_path, config_dir):
    registry = ProviderRegistry(db.connect(), config_dir)
    registry.add(CloudProvider(name="gdrive", state=ProviderState.UNREACHABLE))
    registry.set_auto_upload("gdrive", True)

    service = CloudStorageService(
        db.connect(), adapter=make_adapter(), providers=registry
    )
    assert service.auto_upload_targets() == []


def test_cloud_is_optional_and_local_work_is_unaffected(db, tmp_path, config_dir):
    """A machine with no cloud configured still works."""
    registry = ProviderRegistry(db.connect(), config_dir)
    adapter = make_adapter({"listremotes": CommandResult(returncode=0, stdout="")})
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)

    assert service.sync_providers() == []
    assert service.inventory() == []
