"""The PAM desktop interface.

Six sections, in the order the specification fixes: Archive, Search,
Ingestion, Deletion, Catalogue, Storage.

Only the Archive section is built out so far. The rest are placeholders
so the navigation is honest about what exists rather than hiding the
sections that have not been made yet.

Two rules run through the interface code:

* **Nothing is loaded until it is needed.** The archive holds far more
  items than fit on a screen, so the grid renders only what is visible
  and asks for a thumbnail only when it comes into view.
* **The right-hand panel follows the selection.** No selection hides it
  entirely; one selection shows a preview; several show bulk actions
  instead of pretending there is one single item to preview.
"""

from __future__ import annotations

import logging
import sys

from pam.ui.main_window import MainWindow

__all__ = ["MainWindow", "run"]


def run(argv: list[str] | None = None) -> int:
    """Launch the PAM window."""
    from PySide6.QtWidgets import QApplication

    argv = list(sys.argv if argv is None else argv)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("PAM")
    app.setOrganizationName("PAM")

    window = MainWindow()
    window.show()

    # The desktop notifications are optional, and they are started
    # after the window is up so that a failure to find a notification
    # service cannot stop the application from opening.
    try:
        window.start_notifications()
    except Exception:  # pragma: no cover - best effort
        logging.getLogger(__name__).warning(
            "Could not start the desktop notifications", exc_info=True
        )

    return app.exec()
