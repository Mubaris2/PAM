"""The registry of cloud providers.

A **provider** is one named rclone remote: ``gdrive:``, ``dropbox:``,
``s3:``. rclone already knows how to talk to dozens of backends, and it
already knows how to authenticate to each of them. PAM's job is not to
reimplement any of that — it is to know *which* remotes exist, what
each one is good for, how fast it may be used, and whether it has been
verified.

Three pieces of information are kept per provider:

* **The remote name** — what rclone calls it.
* **The limits** — bandwidth and concurrency, from
  :mod:`pam.storage.cloud.bandwidth`.
* **The verification state** — whether PAM has proved it can actually
  read from this remote and that the copy it holds is intact.

The verification state is the one that matters for safety. **An
unverified cloud provider never counts toward the two-copy deletion
rule.** A remote that exists in rclone's config is not evidence that
PAM can read it; only a successful round trip is. The state therefore
starts as *unverified* and stays that way until a check succeeds, and
it is stored in the database so a restart does not quietly promote an
unverified provider to a verified one.

The provider list itself is a setting, not part of the database: which
remotes exist is a property of rclone's configuration, which lives in
the user's own config directory.
"""

from __future__ import annotations

import enum
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.storage.cloud.bandwidth import ProviderLimits

logger = logging.getLogger(__name__)


class ProviderState(str, enum.Enum):
    """How much PAM knows about a provider."""

    #: PAM has never checked this provider.
    UNKNOWN = "unknown"

    #: PAM checked and the check failed, or the provider is unreachable.
    UNREACHABLE = "unreachable"

    #: PAM can talk to the provider, but the copy has not been
    #: re-verified against the original's content hash.
    CONNECTED = "connected"

    #: The provider was checked and its copy matches. Only this state
    #: counts toward the two-copy rule.
    VERIFIED = "verified"

    @property
    def counts_toward_deletion(self) -> bool:
        """True when copies on this provider may count as a safe copy.

        Only a *verified* provider does. An unverified one never does,
        no matter how well everything else looks.
        """
        return self is ProviderState.VERIFIED


@dataclass
class CloudProvider:
    """One cloud provider, as PAM knows it."""

    #: The rclone remote name, without the trailing colon.
    name: str
    #: The rclone backend type, when it could be worked out.
    backend_type: str | None = None
    #: The provider's limits.
    limits: ProviderLimits = field(default_factory=ProviderLimits)
    #: How much PAM knows about the provider.
    state: ProviderState = ProviderState.UNKNOWN
    #: The last thing that happened, for the user to read.
    detail: str = ""
    #: The total space the provider reports, when it reports one.
    total_bytes: int | None = None
    #: The space still free, when the provider reports it.
    free_bytes: int | None = None
    #: Whether uploads happen without the user asking.
    auto_upload: bool = False
    #: The folder on the remote that PAM keeps the archive in.
    remote_path: str = "PAM/Media"

    @property
    def remote(self) -> str:
        """The remote as rclone addresses it, with the trailing colon."""
        return f"{self.name}:"

    @property
    def is_verified(self) -> bool:
        """True when the provider has been verified."""
        return self.state is ProviderState.VERIFIED

    @property
    def counts_toward_deletion(self) -> bool:
        """True when copies here count toward the two-copy rule."""
        return self.state.counts_toward_deletion

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.backend_type:
            name = f"{self.name} ({self.backend_type})"
        else:
            name = self.name
        if self.state is ProviderState.VERIFIED:
            return f"{name}: verified."
        if self.state is ProviderState.CONNECTED:
            return f"{name}: reachable, but its copies are not verified yet."
        if self.state is ProviderState.UNREACHABLE:
            return f"{name}: unreachable. {self.detail}".strip()
        return f"{name}: not checked yet."

    def to_dict(self) -> dict:
        """The provider as plain data, for the settings file."""
        return {
            "name": self.name,
            "backend_type": self.backend_type,
            "state": self.state.value,
            "detail": self.detail,
            "total_bytes": self.total_bytes,
            "free_bytes": self.free_bytes,
            "auto_upload": self.auto_upload,
            "remote_path": self.remote_path,
            "limits": {
                "upload_bytes_per_second": self.limits.upload_bytes_per_second,
                "download_bytes_per_second": self.limits.download_bytes_per_second,
                "max_concurrent_uploads": self.limits.max_concurrent_uploads,
                "max_concurrent_downloads": self.limits.max_concurrent_downloads,
            },
        }

    @staticmethod
    def from_dict(data: dict) -> "CloudProvider":
        """Build a provider from plain data."""
        raw_limits = data.get("limits") or {}
        limits = ProviderLimits(
            upload_bytes_per_second=raw_limits.get("upload_bytes_per_second"),
            download_bytes_per_second=raw_limits.get("download_bytes_per_second"),
            max_concurrent_uploads=raw_limits.get("max_concurrent_uploads"),
            max_concurrent_downloads=raw_limits.get("max_concurrent_downloads"),
        )
        try:
            state = ProviderState(data.get("state", ProviderState.UNKNOWN.value))
        except ValueError:
            state = ProviderState.UNKNOWN
        return CloudProvider(
            name=str(data.get("name", "")),
            backend_type=data.get("backend_type"),
            limits=limits,
            state=state,
            detail=str(data.get("detail", "")),
            total_bytes=data.get("total_bytes"),
            free_bytes=data.get("free_bytes"),
            auto_upload=bool(data.get("auto_upload", False)),
            remote_path=str(data.get("remote_path", "PAM/Media")),
        )


class ProviderRegistry:
    """The providers PAM knows about, and their settings.

    The provider list lives in the config directory, as JSON. The
    *verification* state also lives in the database, because it is a
    fact about the archive's safety rather than a preference: a
    provider that has not been checked must not be able to become
    "verified" by editing a file.
    """

    def __init__(self, connection=None, config_dir: Path | str | None = None):
        self.connection = connection
        self._config_dir = Path(config_dir) if config_dir else None
        self._providers: dict[str, CloudProvider] = {}

    # -- the settings file ------------------------------------------------

    def path(self) -> Path:
        """Where the provider settings are stored."""
        if self._config_dir is not None:
            return self._config_dir / "cloud_providers.json"
        from pam.config import AppConfig

        return AppConfig.load().config_path.parent / "cloud_providers.json"

    # -- reading and writing ----------------------------------------------

    def load(self) -> dict[str, CloudProvider]:
        """Read the providers from the settings file."""
        path = self.path()
        if not path.exists():
            self._providers = {}
            return self._providers
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Could not read %s; using no cloud providers", path)
            self._providers = {}
            return self._providers

        raw = data.get("providers") if isinstance(data, dict) else data
        providers: dict[str, CloudProvider] = {}
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                provider = CloudProvider.from_dict(entry)
                if provider.name:
                    providers[provider.name] = provider
        self._providers = providers
        return self._providers

    def save(self, providers: dict[str, CloudProvider] | None = None) -> None:
        """Write the providers to the settings file."""
        current = providers if providers is not None else self._providers
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {"providers": [p.to_dict() for p in current.values()]},
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("Could not save the cloud provider settings: %s", exc)
        self._providers = current

    # -- the provider list -------------------------------------------------

    def add(self, provider: CloudProvider) -> CloudProvider:
        """Add or replace a provider."""
        providers = self.load()
        providers[provider.name] = provider
        self.save(providers)
        return provider

    def remove(self, name: str) -> None:
        """Forget a provider."""
        providers = self.load()
        providers.pop(name, None)
        self.save(providers)

    def get(self, name: str) -> CloudProvider | None:
        """One provider by name."""
        return self.load().get(name)

    def list_all(self) -> list[CloudProvider]:
        """Every known provider."""
        return list(self.load().values())

    def names(self) -> list[str]:
        """The names of every known provider."""
        return list(self.load())

    def set_limits(self, name: str, limits: ProviderLimits) -> None:
        """Change one provider's limits."""
        providers = self.load()
        provider = providers.get(name)
        if provider is None:
            raise KeyError(name)
        provider.limits = limits
        self.save(providers)

    def set_auto_upload(self, name: str, enabled: bool) -> None:
        """Turn automatic upload on or off for a provider."""
        providers = self.load()
        provider = providers.get(name)
        if provider is None:
            raise KeyError(name)
        provider.auto_upload = enabled
        self.save(providers)

    def auto_upload_providers(self) -> list[CloudProvider]:
        """The providers that upload without being asked."""
        return [p for p in self.list_all() if p.auto_upload]

    # -- verification state ------------------------------------------------

    def set_state(
        self,
        name: str,
        state: ProviderState,
        detail: str = "",
        total_bytes: int | None = None,
        free_bytes: int | None = None,
    ) -> CloudProvider:
        """Record what PAM knows about a provider.

        The state is written to the settings file *and* to the database,
        when there is a database. The database copy is the one the
        deletion rule reads, because it cannot be edited by hand.
        """
        providers = self.load()
        provider = providers.get(name)
        if provider is None:
            provider = CloudProvider(name=name)
            providers[name] = provider

        provider.state = state
        provider.detail = detail
        if total_bytes is not None:
            provider.total_bytes = total_bytes
        if free_bytes is not None:
            provider.free_bytes = free_bytes
        self.save(providers)

        self._persist_state(provider)
        return provider

    def _persist_state(self, provider: CloudProvider) -> None:
        """Write the provider's state into the database."""
        if self.connection is None:
            return
        try:
            self.connection.execute(
                "INSERT INTO cloud_providers (provider_name, backend_type, state, "
                "detail, total_bytes, free_bytes, auto_upload, updated_at) "
                "VALUES (?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ', 'now')) "
                "ON CONFLICT(provider_name) DO UPDATE SET "
                "backend_type=excluded.backend_type, state=excluded.state, "
                "detail=excluded.detail, total_bytes=excluded.total_bytes, "
                "free_bytes=excluded.free_bytes, auto_upload=excluded.auto_upload, "
                "updated_at=excluded.updated_at",
                (
                    provider.name,
                    provider.backend_type,
                    provider.state.value,
                    provider.detail,
                    provider.total_bytes,
                    provider.free_bytes,
                    1 if provider.auto_upload else 0,
                ),
            )
            self.connection.commit()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not record the state of %s: %s", provider.name, exc)

    def verified_providers(self) -> list[CloudProvider]:
        """The providers whose copies count toward the two-copy rule."""
        return [p for p in self.list_all() if p.counts_toward_deletion]

    def counts_toward_deletion(self, name: str) -> bool:
        """True when a provider's copies count toward the two-copy rule.

        The database is consulted first, because it is the record the
        deletion rule reads. A provider that is not in the database at
        all has not been verified, and never counts.
        """
        if self.connection is not None:
            row = self.connection.execute(
                "SELECT state FROM cloud_providers WHERE provider_name = ?",
                (name,),
            ).fetchone()
            if row is None:
                return False
            try:
                return ProviderState(row["state"]).counts_toward_deletion
            except ValueError:
                return False

        provider = self.get(name)
        return provider.counts_toward_deletion if provider else False
