"""External tools: what they are, where they come from, and how to get them.

PAM leans on a few programs that live outside it: ExifTool for image
metadata, FFprobe for video metadata, ddrescue for imaging damaged
discs. They are genuinely good at what they do, and re-implementing
them would be a worse outcome for the user than telling them which
package to install.

So this module knows two things about each tool:

* **Which package provides it**, per distribution, so the hint PAM
  shows is the command the user can actually paste.
* **Whether it is installed right now**, which the extractors already
  work out for themselves.

**PAM never installs anything.** It has no privilege to do so, and a
desktop application that silently shells out to a package manager is a
desktop application that surprises people. The panel shows the command;
the user runs it. That is the whole contract.

The enabled/disabled state of each extractor is stored here too, in the
config directory, because a preference that resets every time the
application is closed is not a preference.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolPackage:
    """Which package provides a tool, on each distribution."""

    #: The name of the program itself, e.g. ``exiftool``.
    executable: str
    #: The Debian/Ubuntu/Linux Mint package name.
    debian: str
    #: The Arch Linux package name.
    arch: str
    #: The Fedora package name.
    fedora: str

    def package_for(self, distribution: str) -> str:
        """The package name for a distribution."""
        if distribution == "arch":
            return self.arch
        if distribution == "fedora":
            return self.fedora
        return self.debian


#: The external tools PAM knows about, keyed by the name the code uses.
KNOWN_TOOLS: dict[str, ToolPackage] = {
    "exiftool": ToolPackage(
        executable="exiftool",
        debian="libimage-exiftool-perl",
        arch="perl-image-exiftool",
        fedora="perl-Image-ExifTool",
    ),
    "ffprobe": ToolPackage(
        executable="ffprobe",
        debian="ffmpeg",
        arch="ffmpeg",
        fedora="ffmpeg",
    ),
    "ddrescue": ToolPackage(
        executable="ddrescue",
        debian="gddrescue",
        arch="gddrescue",
        fedora="ddrescue",
    ),
}


def detect_distribution(os_release: Path | None = None) -> str:
    """Which distribution this is, as a short name.

    Only three families are distinguished, because only three matter for
    the package names: Debian (which includes Ubuntu and Linux Mint),
    Arch, and Fedora.
    """
    path = os_release or Path("/etc/os-release")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "unknown"

    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"')

    identifiers = {
        values.get("ID", "").lower(),
        *{
            part.strip().lower()
            for part in values.get("ID_LIKE", "").split()
        },
    }

    if "arch" in identifiers or "manjaro" in identifiers:
        return "arch"
    if "fedora" in identifiers or "rhel" in identifiers:
        return "fedora"
    if identifiers & {"debian", "ubuntu", "mint"}:
        return "debian"
    return "unknown"


#: The command that installs a package, per distribution. PAM shows it;
# it never runs it.
INSTALL_COMMANDS = {
    "debian": "sudo apt install",
    "arch": "sudo pacman -S",
    "fedora": "sudo dnf install",
    "unknown": "",
}


@dataclass(frozen=True)
class ToolStatus:
    """What PAM knows about one external tool."""

    name: str
    executable: str
    available: bool
    package: str | None = None
    distribution: str = "unknown"
    detail: str = ""

    @property
    def install_hint(self) -> str:
        """What the user should do about it, if anything.

        The hint is empty when the tool is already installed: telling
        someone to install something they have is noise.
        """
        if self.available:
            return ""
        if not self.package:
            return f"{self.executable} was not found on PATH."

        command = INSTALL_COMMANDS.get(self.distribution, "")
        if not command:
            return (
                f"{self.executable} is not installed. Install the package "
                f"'{self.package}' with your package manager."
            )
        return (
            f"{self.executable} is not installed. Install it with:\n\n"
            f"    {command} {self.package}"
        )


class ToolInspector:
    """Looks up what the external tools are doing on this machine."""

    def __init__(
        self,
        tools: dict[str, ToolPackage] | None = None,
        distribution: str | None = None,
    ):
        self.tools = tools if tools is not None else KNOWN_TOOLS
        self.distribution = (
            distribution if distribution is not None else detect_distribution()
        )

    def status(self, name: str) -> ToolStatus:
        """What is known about one tool."""
        package = self.tools.get(name)
        executable = package.executable if package else name
        available = shutil.which(executable) is not None

        return ToolStatus(
            name=name,
            executable=executable,
            available=available,
            package=package.package_for(self.distribution) if package else None,
            distribution=self.distribution,
            detail=(
                ""
                if available
                else f"{executable} was not found on PATH"
            ),
        )

    def statuses(self, names: list[str]) -> list[ToolStatus]:
        """What is known about several tools."""
        return [self.status(name) for name in names]

    def hint_for(self, name: str) -> str:
        """The install hint for one tool."""
        return self.status(name).install_hint


# --------------------------------------------------------------------------
# The enabled/disabled state
# --------------------------------------------------------------------------


@dataclass
class ExtractorSettings:
    """Which extractors the user has switched on.

    An extractor that is switched off is not run during ingestion or
    re-extraction. It is not *removed*: it stays in the list, still
    showing whether it is installed, so the user can turn it back on
    when they want to.
    """

    #: The extractors that are off. Everything else is on.
    disabled: list[str] = field(default_factory=list)

    def is_enabled(self, name: str) -> bool:
        return name not in self.disabled

    def set_enabled(self, name: str, enabled: bool) -> None:
        if enabled:
            self.disabled = [n for n in self.disabled if n != name]
        elif name not in self.disabled:
            self.disabled.append(name)

    def to_dict(self) -> dict:
        return {"version": 1, "disabled": list(self.disabled)}

    @staticmethod
    def from_dict(data: dict | None) -> "ExtractorSettings":
        if not isinstance(data, dict):
            return ExtractorSettings()
        raw = data.get("disabled")
        if not isinstance(raw, list):
            return ExtractorSettings()
        return ExtractorSettings(disabled=[str(n) for n in raw if str(n)])


class ExtractorSettingsStore:
    """Reads and writes the extractor's enabled state.

    The state lives in the config directory, as its own small file, for
    the same reason the quick-search fields do: rebuilding the database
    should not cost the user their preferences.
    """

    def __init__(self, config_dir: Path | str | None = None):
        self._config_dir = Path(config_dir) if config_dir else None
        self._settings = ExtractorSettings()

    def path(self) -> Path:
        """Where the setting is stored."""
        if self._config_dir is not None:
            return self._config_dir / "extractors.json"
        from pam.config import AppConfig

        return AppConfig.load().config_path.parent / "extractors.json"

    def load(self) -> ExtractorSettings:
        """Read the setting, falling back to "everything on"."""
        path = self.path()
        if not path.exists():
            self._settings = ExtractorSettings()
            return self._settings
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.warning("Could not read %s; using the defaults", path)
            self._settings = ExtractorSettings()
            return self._settings
        self._settings = ExtractorSettings.from_dict(data)
        return self._settings

    def save(self, settings: ExtractorSettings) -> None:
        """Write the setting."""
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings.to_dict(), indent=2), encoding="utf-8")
        self._settings = settings

    def is_enabled(self, name: str) -> bool:
        return self.load().is_enabled(name)

    def set_enabled(self, name: str, enabled: bool) -> None:
        """Turn one extractor on or off, and remember it."""
        settings = self.load()
        settings.set_enabled(name, enabled)
        self.save(settings)

    def apply_to(self, registry) -> None:
        """Push the stored state onto an extractor registry."""
        settings = self.load()
        for name in registry.names:
            registry.set_enabled(name, settings.is_enabled(name))


# --------------------------------------------------------------------------
# Re-extraction
# --------------------------------------------------------------------------


@dataclass
class ReExtractionResult:
    """What one re-extraction did."""

    media_id: str
    #: How many base fields were written.
    fields_written: int = 0
    #: The extractors that ran.
    extractors: list[str] = field(default_factory=list)
    #: The extractors that could not run, and why.
    skipped: list[str] = field(default_factory=list)
    #: True when something went wrong.
    failed: bool = False
    detail: str = ""

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.failed:
            return self.detail or "The re-extraction failed."
        parts = [f"{self.fields_written} field(s) written"]
        if self.extractors:
            parts.append("by " + ", ".join(self.extractors))
        if self.skipped:
            parts.append("skipped " + ", ".join(self.skipped))
        return "; ".join(parts) + "."


class ReExtractor:
    """Runs the enabled extractors over media that is already in the archive.

    Two rules make this safe to run over an existing archive:

    * **Only the base layer is touched.** The user corrections live in
      their own table and are never rewritten, so re-extracting can
      never lose a correction.
    * **A failed extraction writes nothing.** An extractor that is
      missing or that fails leaves the previous base values in place,
      rather than blanking them.
    """

    def __init__(self, connection, registry=None, store=None):
        from pam.media.repository import MediaService
        from pam.metadata.registry import ExtractorRegistry
        from pam.metadata.store import MetadataStore

        self.connection = connection
        self.registry = registry or ExtractorRegistry()
        self.store = store or MetadataStore(connection)
        self.media = MediaService(connection)

    def re_extract(self, media_id: str) -> ReExtractionResult:
        """Run the enabled extractors over one media item."""
        result = ReExtractionResult(media_id=media_id)

        media = self.media.repository.get(media_id)
        if media is None:
            result.failed = True
            result.detail = "The media item is not in the archive."
            return result

        source = self._source_path(media)
        if source is None or not Path(source).exists():
            result.failed = True
            result.detail = (
                "The original file is not reachable, so it cannot be read "
                "again."
            )
            return result

        chosen = self.registry.extractors_for(media.media_type)
        if not chosen:
            result.skipped.append(
                "no enabled extractor handles this kind of file"
            )
            return result

        # Clear the fields these extractors wrote last time, so a field
        # they no longer report does not linger as a stale value.
        for extractor in chosen:
            self.store.clear_extractor_fields(media_id, extractor.name)

        for result_item in self.registry.extract(source, media_type=media.media_type):
            if result_item.is_ok:
                written = self.store.store_result(media_id, result_item)
                result.fields_written += written
                result.extractors.append(result_item.extractor)
            else:
                result.skipped.append(
                    f"{result_item.extractor}: {result_item.detail or result_item.status.value}"
                )

        return result

    def re_extract_many(self, media_ids: list[str]) -> list[ReExtractionResult]:
        """Run the re-extraction over several media items."""
        return [self.re_extract(media_id) for media_id in media_ids]

    @staticmethod
    def _source_path(media) -> str | None:
        """The path the content can be read from right now."""
        raw = media.original_source_path or ""
        for line in raw.splitlines():
            candidate = line.strip()
            if candidate and Path(candidate).exists():
                return candidate
        return None
