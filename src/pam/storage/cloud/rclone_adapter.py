"""Talking to cloud providers through ``rclone``.

PAM does not implement a Google Drive client, an S3 client, a Dropbox
client, and twenty more. ``rclone`` already does all of that, and it
already knows the authentication dance for each one. So PAM wraps
``rclone`` rather than replacing it.

Three rules shape the wrapper.

**The tool is never installed by PAM.** If ``rclone`` is not on the
machine, the result says so. A desktop application that silently shells
out to a package manager is a desktop application that surprises people.

**A remote that exists is not a remote that works.** rclone's config
file lists remotes the user set up once, possibly years ago, with
credentials that have since expired. So a provider starts *unverified*
and only becomes verified after a real round trip: list the remote,
hash what is there, and compare it with the original's content hash.
**An unverified provider never counts toward the two-copy rule**, and
that rule is read from the database, not from a setting the user could
edit.

**Cloud is optional.** Every operation in this module reports what it
could not do rather than raising. A machine with no cloud configured
works exactly as it did before.

The adapter is deliberately thin. It builds the command line, runs it,
and turns the output into data. All the decisions — what to upload,
whether a provider may be used, how fast — live elsewhere.
"""

from __future__ import annotations

import enum
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from pam.ingestion.imaging import CommandResult, CommandRunner, SubprocessRunner
from pam.storage.cloud.bandwidth import (
    BandwidthBudget,
    TransferDirection,
    format_rate,
)

logger = logging.getLogger(__name__)

#: The program used for cloud transfers. On Mint this comes from the
#: ``rclone`` package; PAM never installs it by itself.
EXECUTABLE = "rclone"

#: How long a single rclone command may take before it is given up on.
DEFAULT_TIMEOUT = 600


class CloudStatus(str, enum.Enum):
    """What happened during a cloud operation."""

    #: It worked.
    OK = "ok"

    #: ``rclone`` is not installed.
    UNAVAILABLE = "unavailable"

    #: The remote could not be reached, or the credentials are wrong.
    UNREACHABLE = "unreachable"

    #: The operation failed for some other reason.
    FAILED = "failed"


@dataclass(frozen=True)
class RemoteFile:
    """One file on a remote."""

    #: The path relative to the listed directory.
    path: str
    #: The file name on its own.
    name: str
    #: The size in bytes.
    size: int = 0
    #: The modification time, as rclone reports it.
    modified: str | None = None
    #: True when the entry is a directory rather than a file.
    is_dir: bool = False
    #: The hashes the backend reported, keyed by algorithm.
    hashes: dict[str, str] = field(default_factory=dict)

    @property
    def sha256(self) -> str | None:
        """The SHA-256 of the file, when the backend reported one."""
        return self.hashes.get("sha-256") or self.hashes.get("sha256")

@dataclass(frozen=True)
class CloudResult:
    """The outcome of one cloud operation."""

    status: CloudStatus
    detail: str = ""
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        """True when the operation worked."""
        return self.status is CloudStatus.OK

    @property
    def unavailable(self) -> bool:
        """True when rclone itself is not installed."""
        return self.status is CloudStatus.UNAVAILABLE

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.status is CloudStatus.OK:
            return "Done."
        if self.status is CloudStatus.UNAVAILABLE:
            return (
                "rclone is not installed, so the cloud operation could not "
                "run. Install the rclone package to use cloud storage."
            )
        if self.status is CloudStatus.UNREACHABLE:
            return f"The provider could not be reached. {self.detail}".strip()
        return self.detail or "The cloud operation failed."


@dataclass(frozen=True)
class ProviderCapacity:
    """How much space a provider says it has."""

    total_bytes: int | None = None
    used_bytes: int | None = None
    free_bytes: int | None = None
    #: True when the provider does not report its capacity at all.
    unknown: bool = True

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.unknown or self.total_bytes is None:
            return "This provider does not report its capacity."
        parts = [f"{_human_size(self.free_bytes or 0)} free"]
        parts.append(f"of {_human_size(self.total_bytes)}")
        return " ".join(parts) + "."


@dataclass
class UploadOutcome:
    """What one upload did."""

    media_id: str
    provider: str
    remote_path: str
    status: CloudStatus
    bytes_sent: int = 0
    detail: str = ""

    @property
    def ok(self) -> bool:
        """True when the upload finished."""
        return self.status is CloudStatus.OK


@dataclass
class TransferMeasurement:
    """One transfer, timed so the adaptive cap can learn from it.

    The measurement is handed to the bandwidth manager when the
    transfer finishes. The bytes are the size of the file, which is
    what the transfer was *for*; the time is what it actually took.
    A transfer that failed still reports its time, because a provider
    that is slow should not make PAM think the connection is slow.
    """

    #: The manager the measurement is reported to. It may be None,
    #: which simply means the measurement is thrown away.
    manager: object | None = None
    #: The provider the transfer was against.
    provider: str = ""
    #: Which way the bytes were going.
    direction: TransferDirection = TransferDirection.UPLOAD
    #: How many bytes the transfer was for.
    bytes_moved: int = 0
    #: How long the transfer took, in seconds.
    seconds: float = 0.0
    #: Whether the measurement has been reported.
    reported: bool = False

    def finish(self, seconds: float) -> None:
        """Report the measurement once the transfer is over."""
        self.seconds = max(0.0, float(seconds))
        if self.reported or self.manager is None:
            return
        self.reported = True
        record = getattr(self.manager, "record", None)
        if callable(record):
            record(
                self.provider,
                self.bytes_moved,
                self.seconds,
                self.direction,
            )


class RcloneAdapter:
    """Runs rclone commands and turns their output into data."""

    def __init__(
        self,
        executable: str = EXECUTABLE,
        runner: CommandRunner | None = None,
        budget: BandwidthBudget | None = None,
        config_path: Path | str | None = None,
        manager: object | None = None,
    ):
        self.executable = executable
        self.runner = runner or SubprocessRunner()
        self.budget = budget or BandwidthBudget()
        self.config_path = Path(config_path) if config_path else None
        #: The bandwidth manager the transfers report to. It may be
        #: None, in which case the transfers are still limited by the
        #: budget but nothing is measured.
        self.manager = manager

    # -- availability -----------------------------------------------------

    def is_available(self) -> bool:
        """True when rclone can be found on this machine."""
        return shutil.which(self.executable) is not None

    def version(self) -> str | None:
        """The installed version, or None when rclone is not available."""
        if not self.is_available():
            return None
        result = self.runner.run([self.executable, "version"], timeout=30)
        if result.returncode != 0:
            return None
        first = result.stdout.strip().splitlines()
        return first[0].strip() if first else None

    # -- building commands ------------------------------------------------

    def _global_args(self) -> list[str]:
        """The arguments every rclone command gets."""
        args: list[str] = []
        if self.config_path is not None:
            args += ["--config", str(self.config_path)]
        return args

    def _transfer_args(
        self,
        provider: str,
        direction: TransferDirection = TransferDirection.UPLOAD,
    ) -> list[str]:
        """The bandwidth and concurrency arguments for a transfer."""
        args = self.budget.rclone_bandwidth_args(provider, direction)
        args += self.budget.rclone_concurrency_args(provider, direction)
        return args

    def _run(
        self,
        arguments: list[str],
        timeout: int | None = DEFAULT_TIMEOUT,
        measure: "TransferMeasurement | None" = None,
    ) -> CloudResult:
        """Run an rclone command and classify the result.

        When a ``measure`` is given, the command is timed and the
        result is fed back to the bandwidth manager, so the adaptive cap
        learns what the connection can actually do.
        """
        if not self.is_available():
            return CloudResult(
                status=CloudStatus.UNAVAILABLE,
                detail=f"{self.executable} is not installed or not on PATH",
            )

        command = [self.executable] + self._global_args() + arguments

        started = time.monotonic()
        result: CommandResult = self.runner.run(command, timeout=timeout)
        elapsed = time.monotonic() - started

        if measure is not None:
            measure.finish(elapsed)

        if result.returncode == 0:
            return CloudResult(
                status=CloudStatus.OK,
                stdout=result.stdout,
                stderr=result.stderr,
            )

        detail = (result.stderr or result.stdout or "").strip()
        lowered = detail.lower()
        unreachable = any(
            word in lowered
            for word in (
                "didn't find section",
                "not found in config file",
                "connection refused",
                "couldn't connect",
                "could not connect",
                "access denied",
                "unauthorized",
                "invalid token",
                "failed to authorize",
                "no such host",
                "timed out",
                "deadline exceeded",
            )
        )
        return CloudResult(
            status=CloudStatus.UNREACHABLE if unreachable else CloudStatus.FAILED,
            detail=detail or "The rclone command failed.",
            stdout=result.stdout,
            stderr=result.stderr,
        )

    # -- the provider list -------------------------------------------------

    def list_remotes(self) -> list[str]:
        """The remotes rclone knows about.

        A remote that is not listed cannot be used at all. A remote that
        *is* listed may still be unusable — see :meth:`check_provider`.
        """
        remotes, _ = self.list_remotes_with_status()
        return remotes

    def list_remotes_with_status(self) -> tuple[list[str], CloudResult]:
        """The remotes rclone knows about, and whether the listing worked.

        The status matters: a failed listing must not be mistaken for
        "there are no remotes", because that would wipe the record of
        every provider the user has.
        """
        result = self._run(["listremotes"], timeout=60)
        if not result.ok:
            return [], result

        remotes = []
        for line in result.stdout.splitlines():
            name = line.strip()
            if name.endswith(":"):
                name = name[:-1]
            if name:
                remotes.append(name)
        return remotes, result

    def backend_type(self, remote: str) -> str | None:
        """The backend type of a remote, when it can be worked out.

        rclone does not print it directly, so it is read out of the
        config file. That is a best-effort answer: a remote defined in
        an encrypted config may not be readable this way.
        """
        config = self.config_path
        if config is None:
            from pam.config import AppConfig

            config = AppConfig.load().config_path.parent / "rclone" / "rclone.conf"
        if not config.exists():
            return None

        try:
            import configparser

            parser = configparser.ConfigParser()
            parser.read(config, encoding="utf-8")
            if remote in parser:
                return parser[remote].get("type")
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not read the rclone config: %s", exc)
        return None

    def create_remote(
        self,
        name: str,
        backend_type: str,
        options: dict[str, str] | None = None,
    ) -> CloudResult:
        """Create a remote in rclone's config, without a browser.

        ``rclone config create`` is the non-interactive form. The
        backend type decides which options are needed, so the caller
        passes them; PAM does not guess credentials.
        """
        arguments = ["config", "create", name, backend_type]
        for key, value in (options or {}).items():
            arguments += [key, str(value)]
        return self._run(arguments, timeout=120)

    def delete_remote(self, name: str) -> CloudResult:
        """Remove a remote from rclone's config."""
        return self._run(["config", "delete", name], timeout=120)

    # -- inventory ---------------------------------------------------------

    def list_files(self, remote: str, path: str = "") -> list[RemoteFile]:
        """The files on a remote, for the inventory.

        rclone's ``lsjson`` prints one JSON object per line, each
        describing one entry. A listing that fails is an empty listing,
        not an error: a provider that is down simply has nothing in it
        right now.
        """
        target = f"{remote}:{path}" if path else f"{remote}:"
        # ``--hash`` asks the backend for its native hashes, which is
        # how a file can be checked without downloading it. Backends
        # with no native SHA-256 simply do not report one.
        result = self._run(["lsjson", target, "--hash"], timeout=300)
        if not result.ok:
            return []

        files: list[RemoteFile] = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            files.append(self._to_remote_file(entry))
        return files

    @staticmethod
    def _to_remote_file(entry: dict) -> RemoteFile:
        """Turn one ``lsjson`` entry into a :class:`RemoteFile`."""
        path = str(entry.get("Path", ""))
        name = str(entry.get("Name") or Path(path).name)
        hashes = entry.get("Hashes") or {}
        if not isinstance(hashes, dict):
            hashes = {}
        return RemoteFile(
            path=path,
            name=name,
            size=int(entry.get("Size") or 0),
            modified=entry.get("ModTime"),
            is_dir=bool(entry.get("IsDir")),
            hashes={str(k).lower(): str(v) for k, v in hashes.items()},
        )

    def capacity(self, remote: str) -> ProviderCapacity:
        """How much space a provider says it has.

        Many backends do not report their capacity. That is not a
        failure: the result says the capacity is unknown rather than
        showing zero, which would look like a full drive.
        """
        result = self._run(["about", f"{remote}:", "--json"], timeout=120)
        if not result.ok:
            return ProviderCapacity(unknown=True)

        try:
            data = json.loads(result.stdout.strip() or "{}")
        except json.JSONDecodeError:
            return ProviderCapacity(unknown=True)

        if not isinstance(data, dict):
            return ProviderCapacity(unknown=True)

        def _int(key: str) -> int | None:
            value = data.get(key)
            if value is None:
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        total = _int("total")
        if total is None:
            return ProviderCapacity(unknown=True)

        return ProviderCapacity(
            total_bytes=total,
            used_bytes=_int("used"),
            free_bytes=_int("free"),
            unknown=False,
        )

    # -- verification ------------------------------------------------------

    def remote_hash(self, remote: str, path: str) -> str | None:
        """The SHA-256 of a file on a remote, when it can be worked out.

        rclone asks the backend for its native hash where one exists,
        and downloads the file to hash it when one does not. Either way
        the answer is a SHA-256, which is what PAM's content hashes use.
        """
        target = f"{remote}:{path}"
        result = self._run(["hashsum", "SHA-256", "--download", target], timeout=900)
        if not result.ok:
            return None

        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or " " not in line:
                continue
            digest, _, name = line.partition(" ")
            if digest:
                return digest.strip()
        return None

    def check_provider(self, remote: str) -> CloudResult:
        """Check that a remote can actually be reached.

        A remote in rclone's config may have expired credentials. This
        asks rclone to list the remote, which is the cheapest operation
        that proves the credentials work.
        """
        result = self._run(["lsjson", f"{remote}:"], timeout=120)
        if result.ok:
            return result
        if result.status is CloudStatus.UNAVAILABLE:
            return result
        return CloudResult(
            status=CloudStatus.UNREACHABLE,
            detail=result.detail,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    # -- transfers ---------------------------------------------------------

    def upload(
        self,
        source: str | Path,
        remote: str,
        remote_path: str,
        provider: str = "",
        on_progress: Callable[[int, int], None] | None = None,
    ) -> CloudResult:
        """Upload one file to a remote.

        The destination name is made unique first, because rclone's
        ``copyto`` replaces the destination when it already exists. PAM
        never overwrites a copy that is already on the remote: the new
        name gets a numeric suffix instead.
        """
        src = Path(source)
        if not src.exists():
            return CloudResult(
                status=CloudStatus.FAILED,
                detail=f"The file to upload does not exist: {src}",
            )

        destination = self.unique_remote_path(remote, remote_path, src.name)
        target = f"{remote}:{destination}"
        arguments = ["copyto", str(src), target]
        arguments += self._transfer_args(provider or remote, TransferDirection.UPLOAD)
        measurement = TransferMeasurement(
            manager=self.manager,
            provider=provider or remote,
            direction=TransferDirection.UPLOAD,
            bytes_moved=src.stat().st_size,
        )
        return self._run(arguments, timeout=3600, measure=measurement)

    def unique_remote_path(self, remote: str, remote_path: str, name: str) -> str:
        """A path on the remote that does not collide with an existing file.

        The preferred name is the original one. When it is taken, a
        numeric suffix is added: ``photo.jpg`` becomes ``photo (2).jpg``.
        The name on the remote never decides the media id, so this is
        safe.
        """
        from pam.media.filenames import unique_filename

        taken = {entry.name for entry in self.list_files(remote, remote_path)}
        chosen = unique_filename(name, existing_paths=taken)
        base = remote_path.rstrip("/")
        return f"{base}/{chosen}" if base else chosen

    def download(
        self,
        remote: str,
        remote_path: str,
        destination: str | Path,
        provider: str = "",
    ) -> CloudResult:
        """Download one file from a remote."""
        target = f"{remote}:{remote_path}"
        arguments = ["copyto", target, str(destination)]
        arguments += self._transfer_args(provider or remote, TransferDirection.DOWNLOAD)

        # The size is not known until the file has arrived, so the
        # transfer is timed here rather than inside ``_run``.
        measurement = TransferMeasurement(
            manager=self.manager,
            provider=provider or remote,
            direction=TransferDirection.DOWNLOAD,
        )
        started = time.monotonic()
        result = self._run(arguments, timeout=3600)
        elapsed = time.monotonic() - started

        if result.ok:
            try:
                measurement.bytes_moved = Path(destination).stat().st_size
            except OSError:
                measurement.bytes_moved = 0
        measurement.finish(elapsed)
        return result

    def delete(self, remote: str, remote_path: str) -> CloudResult:
        """Delete one file from a remote.

        PAM never calls this on its own. It exists for the deletion
        workflow, which has its own confirmation and safety rules.
        """
        return self._run(["deletefile", f"{remote}:{remote_path}"], timeout=300)

    # -- reporting ---------------------------------------------------------

    def describe_limit(self, provider: str) -> str:
        """How fast a provider may currently go."""
        limit = self.budget.effective_limit(provider, TransferDirection.UPLOAD)
        return format_rate(limit)


def _human_size(size: int | None) -> str:
    """A size in words."""
    if not size:
        return "0 bytes"
    units = ("bytes", "KB", "MB", "GB", "TB")
    value = float(size)
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[0]}"
    return f"{value:.1f} {units[index]}"
