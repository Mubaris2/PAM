"""Section routing: which section is shown, and when its UI is built.

PAM has six sections, in an order the specification fixes. Two things
have to be true of the navigation:

* **The order is the specification's, not a preference.** So it is a
  plain list, not something computed.
* **Each section's UI is built once, and kept.** Building it twice
  would lose whatever the user had done inside it, so the router holds
  the page and hands out the same one every time.

**Why the router is its own object rather than part of the window.**
The window is the place where the six sections meet; the router is the
place where the *rules* live — what order, what is built when, what the
current section is. Splitting them means the rules can be tested without
opening a window, and the window stays about layout and wiring.

**Why the pages go straight into the stack.** The stack holds one page
per section, in the specification's order, so "the widget at row 2"
always means the same section. Building the pages as the user visits
them would make the row numbers depend on the order the user happened
to click, and taking a widget back out of a ``QStackedWidget`` — or
nesting a page that already has its own layout inside another one — is
easy to get wrong: Qt can end up destroying a layout item twice at
shutdown.

**What is remembered between runs.** The last section the user was in
is stored in the config directory, so PAM opens where they left off. The
first launch has nothing stored, so it opens on Archive — the section
that shows the archive, which is the sensible place to start.

The stored name is **validated** against the known sections before it is
used. A file that has been edited by hand, or that was written by a
version of PAM with different sections, must not send the user to a
section that does not exist.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SectionSpec:
    """One section: its name and how to build its page."""

    name: str
    factory: Callable[[], QWidget]
    enabled: bool = True


class SectionRouter:
    """Keeps track of the sections, and builds their pages on demand.

    The router exposes the small part of the ``QStackedWidget`` API the
    rest of the application uses, so a caller can ask for "the widget at
    row 2" without knowing whether that section has been built yet. The
    answer is always the real page: asking for it builds it.
    """

    def __init__(
        self,
        stack: QStackedWidget,
        specs: Sequence[SectionSpec],
        on_built: Callable[[str, QWidget], None] | None = None,
    ):
        self._stack = stack
        self._specs = list(specs)
        self._order = [spec.name for spec in self._specs]
        self._pages: dict[str, QWidget] = {}
        self._on_built = on_built

        # Every section's page is put straight into the stack, in the
        # specification's order, so that "the widget at row 2" always
        # means the same section.
        #
        # The pages are built once, at the start. Qt's stacked widget
        # keeps its widgets in an internal layout, and taking a widget
        # back out of it — or nesting a page that already has its own
        # layout inside another one — is easy to get wrong: Qt can end
        # up destroying a layout item twice at shutdown. So the stack's
        # contents are fixed once and only the *shown* page changes.
        for spec in self._specs:
            widget = spec.factory()
            self._stack.addWidget(widget)
            self._pages[spec.name] = widget

            if self._on_built is not None:
                try:
                    self._on_built(spec.name, widget)
                except Exception:  # noqa: BLE001 - a broken hook must not break the app
                    logger.exception("The hook for the %s section failed", spec.name)

    # -- the sections ------------------------------------------------------

    @property
    def order(self) -> tuple[str, ...]:
        """The sections, in order."""
        return tuple(self._order)

    def has(self, name: str) -> bool:
        """Whether this is a section PAM knows about."""
        return name in self._order

    def index_of(self, name: str) -> int:
        """The row of a section, or -1 if it is not a section."""
        try:
            return self._order.index(name)
        except ValueError:
            return -1

    def enabled_sections(self) -> list[str]:
        """The sections that are actually available."""
        return [spec.name for spec in self._specs if spec.enabled]

    # -- building ----------------------------------------------------------

    def is_loaded(self, name: str) -> bool:
        """Whether this section's page has been built."""
        return name in self._pages

    def loaded_names(self) -> list[str]:
        """The sections whose pages have been built, in order."""
        return [name for name in self._order if name in self._pages]

    def page(self, name: str) -> QWidget:
        """The section's page.

        Every page is built when the router is made, so this is a
        lookup: the same page is handed out every time, and the user's
        place inside it is never lost.
        """
        return self._pages[self._order[self._order.index(name)]]

    # -- choosing ----------------------------------------------------------

    def select(self, name: str) -> bool:
        """Show a section."""
        if not self.has(name):
            return False

        self._stack.setCurrentWidget(self._pages[name])
        return True

    def select_index(self, row: int) -> bool:
        """Show the section at a row."""
        if not 0 <= row < len(self._order):
            return False
        return self.select(self._order[row])

    def current_name(self) -> str | None:
        """The name of the section being shown."""
        widget = self._stack.currentWidget()
        if widget is None:
            return None
        for name, page in self._pages.items():
            if page is widget:
                return name
        return None

    def current_row(self) -> int:
        """The row of the section being shown, or -1."""
        widget = self._stack.currentWidget()
        if widget is None:
            return -1
        return self.indexOf(widget)

    def current_widget(self) -> QWidget | None:
        """The page being shown."""
        return self._stack.currentWidget()

    # -- the QStackedWidget-shaped API -------------------------------------

    def count(self) -> int:
        """How many sections there are."""
        return len(self._order)

    def widget(self, row: int) -> QWidget:
        """The page of the section at a row, building it if needed."""
        return self.page(self._order[row])

    def setCurrentIndex(self, row: int) -> None:  # noqa: N802 - Qt's name
        """Show the section at a row."""
        self.select_index(row)

    def indexOf(self, widget: QWidget) -> int:  # noqa: N802 - Qt's name
        """The row of a section's page."""
        for row, name in enumerate(self._order):
            if self._pages.get(name) is widget:
                return row
        return -1


class NavigationState:
    """Which section the user was last in.

    The state is one small JSON file in the config directory — next to
    the settings, not in the database. A database rebuild should not
    cost the user their place, and the file can be looked at and
    understood by a person.

    A name that is not one of PAM's sections is **ignored**. The file
    can be edited by hand and it can be left over from an older version
    of PAM; neither should be able to send the user somewhere that does
    not exist.
    """

    #: The version of the state file.
    VERSION = 1

    def __init__(self, config_dir: Path | str | None = None):
        self._config_dir = Path(config_dir) if config_dir else None

    def path(self) -> Path:
        """Where the state is stored."""
        if self._config_dir is not None:
            return self._config_dir / "navigation.json"

        from pam.config import AppConfig

        return AppConfig.load().config_path.parent / "navigation.json"

    def load(self) -> str | None:
        """The last section, or ``None`` if there is nothing usable."""
        path = self.path()
        if not path.exists():
            return None

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.warning(
                "Could not read %s; starting on the Archive section", path
            )
            return None

        name = data.get("last_section") if isinstance(data, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        return name.strip()

    def save(self, section: str) -> None:
        """Remember the section the user is in."""
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {"version": self.VERSION, "last_section": section}, indent=2
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            # Not being able to remember the section is not worth
            # interrupting the user over.
            logger.warning("Could not write %s", path)


__all__ = ["NavigationState", "SectionRouter", "SectionSpec"]
