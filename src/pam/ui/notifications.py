"""Desktop notifications for the things that matter.

PAM talks to the desktop through the **freedesktop notification
specification**: the ``org.freedesktop.Notifications`` service on the
session bus, which is what KDE Plasma and Cinnamon both provide. There
is no extra package to install and no system service to configure.

**Why D-Bus and not ``QSystemTrayIcon``.** Qt's tray icon has no
buttons on Linux — it can only show a bubble with a single "default"
action. The notification specification has *action buttons*, so the
user can be taken straight to the place the event came from.

**Why jeepney and not PySide6's own D-Bus module.** PySide6 ships
``QtDBus``, but its binding cannot marshal the unsigned 32-bit integer
that the ``Notify`` method requires, so the call cannot be made with it.
jeepney is a pure-Python D-Bus client: no C library, no system package,
and it speaks the typed signatures the specification defines.

**The bus may not be there.** A test machine, a script run, or a
session without a notification server must not break anything. Every
call here is allowed to fail, and a failure is logged and forgotten —
PAM's work never depends on a notification being delivered.

**The settings decide what is shown.** The *Notifications* setting from
the settings screen has three values:

* **None** — nothing is ever shown;
* **Important only** (the default) — only the events that need a
  person;
* **All** — everything, including routine background work.

**The action opens the right place.** A notification about a corrupted
copy takes the user to Storage; one about a deletion takes them to
Deletion; one about a failed job takes them to that job's section, or
to the job monitor when the job has no section of its own.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from dataclasses import dataclass, field
from typing import Callable

from pam.jobs.events import (
    EventImportance,
    ImportantEvent,
    classify_corruption,
    classify_deletion,
    classify_job_event,
    classify_recovery,
)
from pam.jobs.models import JobState
from pam.settings.models import NotificationLevel

logger = logging.getLogger(__name__)


#: The service and object that own desktop notifications.
NOTIFICATIONS_SERVICE = "org.freedesktop.Notifications"
NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"

#: How long a notification stays on screen, in milliseconds. ``-1`` would
#: mean "the server decides"; PAM asks for ten minutes, because these
#: are messages about an archive that may need attention later.
EXPIRE_TIMEOUT_MS = 10 * 60 * 1000


@dataclass
class NotificationAction:
    """A button on the notification.

    ``key`` is what the notification server sends back when the button is
    pressed; ``section`` is the part of the application it opens.
    """

    key: str
    label: str
    section: str = ""


@dataclass
class SentNotification:
    """A notification that has been sent, as plain data."""

    notification_id: int | None
    summary: str
    body: str
    actions: list[NotificationAction] = field(default_factory=list)


class Notifier:
    """What PAM needs from a notification service.

    The real one talks to D-Bus; the one in the tests records what it
    was asked to show. This is the seam that makes the whole feature
    testable without a desktop session.
    """

    def notify(
        self,
        summary: str,
        body: str,
        actions: list[NotificationAction] | None = None,
    ) -> int | None:
        raise NotImplementedError

    def close(self) -> None:
        """Nothing to close by default."""


class RecordingNotifier(Notifier):
    """A notifier that records instead of showing anything.

    Used by the tests, and by anyone who wants to see what PAM *would*
    have said.
    """

    def __init__(self) -> None:
        self.sent: list[SentNotification] = []
        self.closed = False

    def notify(
        self,
        summary: str,
        body: str,
        actions: list[NotificationAction] | None = None,
    ) -> int | None:
        self.sent.append(
            SentNotification(
                notification_id=len(self.sent) + 1,
                summary=summary,
                body=body,
                actions=list(actions or []),
            )
        )
        return len(self.sent)

    def close(self) -> None:
        self.closed = True


class FreedesktopNotifier(Notifier):
    """Desktop notifications over the freedesktop D-Bus specification.

    The connection lives on its own thread: the thread sends the
    notifications and waits for the ``ActionInvoked`` signal that says
    the user pressed a button. Keeping both on one thread means no
    locking is needed around the socket.
    """

    def __init__(
        self,
        app_name: str = "PAM",
        on_action: Callable[[str, str], None] | None = None,
        timeout: float = 5.0,
    ):
        self.app_name = app_name
        self.on_action = on_action
        self.timeout = timeout
        self._requests: queue.Queue = queue.Queue()
        self._handlers: dict[int, list[NotificationAction]] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._available = False
        self._capabilities: tuple[str, ...] = ()
        self._next_id = 1

    # -- starting and stopping -------------------------------------------

    def start(self) -> bool:
        """Open the connection and listen for action clicks.

        Returns True when the notification service is available. A
        failure is not an error: PAM simply stays quiet.
        """
        if self._thread is not None:
            return self._available
        self._thread = threading.Thread(
            target=self._run, name="pam-notifications", daemon=True
        )
        self._thread.start()
        # Give the thread a moment to open the bus and ask the server
        # what it can do.
        for _ in range(50):
            if self._available or not self._thread.is_alive():
                break
            threading.Event().wait(0.05)
        return self._available

    def close(self) -> None:
        """Stop the listener thread."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None

    # -- sending ----------------------------------------------------------

    def notify(
        self,
        summary: str,
        body: str,
        actions: list[NotificationAction] | None = None,
    ) -> int | None:
        """Show a notification. Returns the server's id, or None."""
        if not self._available:
            return None
        actions = list(actions or [])
        result: queue.Queue = queue.Queue(maxsize=1)
        self._requests.put(("notify", summary, body, actions, result))
        try:
            return result.get(timeout=self.timeout)
        except queue.Empty:
            logger.warning("The notification server did not answer in time")
            return None

    # -- the D-Bus thread --------------------------------------------------

    def _run(self) -> None:
        """Own the D-Bus connection for the lifetime of the notifier."""
        try:
            from jeepney import HeaderFields
            from jeepney.bus_messages import message_bus
            from jeepney.io.blocking import Proxy
            from jeepney.wrappers import MessageGenerator, new_method_call
        except ImportError:  # pragma: no cover - jeepney is a dependency
            logger.warning("jeepney is not available; no desktop notifications")
            return

        connection = None
        try:
            from jeepney.io.blocking import open_dbus_connection

            connection = open_dbus_connection(bus="SESSION")
        except Exception as exc:
            logger.info("No session bus, so no desktop notifications: %s", exc)
            return

        try:
            proxy = Proxy(_NotificationsInterface(), connection, timeout=self.timeout)
            capabilities = proxy.GetCapabilities()
            self._capabilities = tuple(capabilities[0])
            self._available = True

            # Ask the bus to tell us when an action is pressed.
            proxy_bus = Proxy(message_bus, connection, timeout=self.timeout)
            proxy_bus.AddMatch(
                _action_match_rule(),
                _timeout=self.timeout,
            )
        except Exception as exc:
            logger.info("No notification service available: %s", exc)
            self._available = False
            connection.close()
            return

        try:
            while not self._stop.is_set():
                self._serve(connection, proxy)
        finally:
            try:
                connection.close()
            except Exception:  # pragma: no cover - best effort
                pass

    def _serve(self, connection, proxy) -> None:
        """Handle one request or one incoming signal."""
        from jeepney import HeaderFields, MessageType

        # Requests are handled first, so a notification is never delayed
        # by a signal that has not arrived.
        try:
            request = self._requests.get_nowait()
        except queue.Empty:
            request = None

        if request is not None:
            kind, summary, body, actions, result = request
            notification_id = self._send(proxy, summary, body, actions)
            result.put(notification_id)
            return

        try:
            message = connection.receive(timeout=0.2)
        except TimeoutError:
            return
        except Exception:
            return

        if message.header.message_type is not MessageType.signal:
            return
        if message.header.fields.get(HeaderFields.member) != "ActionInvoked":
            return
        body_values = message.body
        if not body_values or len(body_values) < 2:
            return
        notification_id, action_key = body_values[0], body_values[1]
        with self._lock:
            self._handlers.pop(int(notification_id), None)
        if self.on_action is not None:
            try:
                self.on_action(str(action_key), str(notification_id))
            except Exception:  # pragma: no cover - a handler must not break us
                logger.exception("The notification action handler failed")

    def _send(self, proxy, summary: str, body: str, actions: list[NotificationAction]) -> int | None:
        """Call ``Notify`` and remember what the buttons do."""
        action_pairs: list[str] = []
        for action in actions:
            action_pairs.extend([action.key, action.label])

        try:
            reply = proxy.Notify(
                self.app_name,
                0,
                "application-x-executable",
                summary,
                body,
                action_pairs,
                {},
                EXPIRE_TIMEOUT_MS,
            )
        except Exception as exc:
            logger.info("Could not show a desktop notification: %s", exc)
            return None

        notification_id = int(reply[0])
        if actions:
            with self._lock:
                self._handlers[notification_id] = list(actions)
        return notification_id

    # -- actions -----------------------------------------------------------

    def actions_for(self, notification_id: int) -> list[NotificationAction]:
        """The buttons belonging to a notification."""
        with self._lock:
            return list(self._handlers.get(int(notification_id), []))


def _action_match_rule():
    """The bus rule that delivers the ``ActionInvoked`` signal."""
    from jeepney import MatchRule

    return MatchRule(
        type="signal",
        interface=NOTIFICATIONS_INTERFACE,
        member="ActionInvoked",
        path=NOTIFICATIONS_PATH,
    )


class _NotificationsInterface:
    """The ``org.freedesktop.Notifications`` methods PAM uses.

    jeepney needs a message generator with the right signature, so the
    two methods are written out here rather than generated from an
    introspection XML.
    """

    def __init__(self):
        from jeepney.wrappers import MessageGenerator

        class _Generator(MessageGenerator):
            interface = NOTIFICATIONS_INTERFACE

            def Notify(
                self,
                app_name,
                replaces_id,
                app_icon,
                summary,
                body,
                actions,
                hints,
                expire_timeout,
            ):
                from jeepney.wrappers import new_method_call

                return new_method_call(
                    self,
                    "Notify",
                    "susssasa{sv}i",
                    (
                        app_name,
                        replaces_id,
                        app_icon,
                        summary,
                        body,
                        actions,
                        hints,
                        expire_timeout,
                    ),
                )

            def GetCapabilities(self):
                from jeepney.wrappers import new_method_call

                return new_method_call(self, "GetCapabilities")

        self._generator = _Generator(NOTIFICATIONS_PATH, NOTIFICATIONS_SERVICE)

    def __getattr__(self, item):
        return getattr(self._generator, item)


class NotificationManager:
    """Decides what PAM says, and says it.

    This is the part the rest of the application talks to. It knows the
    user's notification setting, it turns an :class:`ImportantEvent`
    into a notification with the right buttons, and it sends the
    notification.
    """

    def __init__(
        self,
        notifier: Notifier | None = None,
        settings_store=None,
        open_section: Callable[[str], None] | None = None,
        open_jobs: Callable[[], None] | None = None,
    ):
        self.notifier = notifier
        self._settings_store = settings_store
        self.open_section = open_section
        self.open_jobs = open_jobs
        self._pending_actions: dict[int, list[NotificationAction]] = {}

    # -- the settings -------------------------------------------------------

    def level(self) -> NotificationLevel:
        """The user's notification setting."""
        if self._settings_store is None:
            return NotificationLevel.IMPORTANT_ONLY
        try:
            return self._settings_store.load().notifications
        except Exception:  # pragma: no cover - a broken file must not break PAM
            logger.warning("Could not read the notification setting", exc_info=True)
            return NotificationLevel.IMPORTANT_ONLY

    def is_enabled_for(self, event: ImportantEvent) -> bool:
        """Whether this event should be shown at all."""
        level = self.level()
        if level is NotificationLevel.NONE:
            return False
        if level is NotificationLevel.ALL:
            return True
        return event.importance is EventImportance.IMPORTANT

    # -- showing ------------------------------------------------------------

    def notify_event(self, event: ImportantEvent) -> bool:
        """Show an event, if the settings allow it.

        Returns True when a notification was sent.
        """
        if not self.is_enabled_for(event):
            return False
        if self.notifier is None:
            return False

        actions = self.actions_for(event)
        notification_id = self.notifier.notify(event.summary, event.body, actions)
        if notification_id is not None:
            self._pending_actions[int(notification_id)] = list(actions)
        return notification_id is not None

    def actions_for(self, event: ImportantEvent) -> list[NotificationAction]:
        """The buttons a notification should carry."""
        actions: list[NotificationAction] = []
        if event.section:
            actions.append(
                NotificationAction(
                    key="open-section",
                    label=f"Open {event.section}",
                    section=event.section,
                )
            )
        if event.job_id:
            actions.append(NotificationAction(key="open-jobs", label="Open Jobs…"))
        return actions

    def handle_action(self, action_key: str, notification_id: str) -> None:
        """Do what the user asked for when they pressed a button."""
        actions = self._pending_actions.pop(int(notification_id), [])
        section = ""
        for action in actions:
            if action.key == action_key:
                section = action.section
                break

        if action_key == "open-jobs" and self.open_jobs is not None:
            self.open_jobs()
            return
        if section and self.open_section is not None:
            self.open_section(section)
            return
        if action_key == "default" and self.open_section is not None:
            # Clicking the notification itself opens the first place it
            # knows about.
            for action in actions:
                if action.section:
                    self.open_section(action.section)
                    return

    # -- the events PAM raises ---------------------------------------------

    def notify_job_event(
        self,
        job=None,
        event_type: str = "",
        message: str = "",
        event_data: dict | None = None,
    ) -> bool:
        """Show an event about a job."""
        event = classify_job_event(job, event_type, message, event_data)
        return self.notify_event(event)

    def notify_corruption(
        self,
        corrupted: int,
        missing: int = 0,
        media_ids: list[str] | None = None,
    ) -> bool:
        """Show the result of an integrity scan."""
        if corrupted <= 0 and missing <= 0:
            return False
        return self.notify_event(
            classify_corruption(corrupted, missing, media_ids)
        )

    def notify_deletion(
        self,
        deleted: int,
        failed: int = 0,
        media_ids: list[str] | None = None,
    ) -> bool:
        """Show the result of a deletion."""
        if deleted <= 0 and failed <= 0:
            return False
        return self.notify_event(classify_deletion(deleted, failed, media_ids))

    def notify_recovery(
        self,
        restored: int,
        failed: int = 0,
        media_ids: list[str] | None = None,
    ) -> bool:
        """Show the result of a recovery."""
        if restored <= 0 and failed <= 0:
            return False
        return self.notify_event(classify_recovery(restored, failed, media_ids))


class JobCompletionWatcher:
    """Notices when important jobs finish.

    The job system writes every state change to the ``jobs`` table, and
    the worker threads are not allowed to touch the user interface. So
    the watcher *polls* the table and compares what it finds with what
    it saw last time. A job that has reached a terminal state — and is
    new to the watcher — is judged by
    :func:`~pam.jobs.events.classify_job_event` and, if it matters,
    shown.
    """

    #: The states a watcher looks for.
    WATCHED_STATES = (
        JobState.SUCCEEDED,
        JobState.FAILED,
        JobState.NEEDS_REVIEW,
    )

    def __init__(self, scheduler, manager: NotificationManager):
        self.scheduler = scheduler
        self.manager = manager
        self._seen: set[tuple[str, str]] = set()

    def poll(self) -> list[ImportantEvent]:
        """Look for jobs that have finished since the last look."""
        shown: list[ImportantEvent] = []
        for state in self.WATCHED_STATES:
            for job in self.scheduler.list_jobs(state=state):
                key = (job.job_id, job.state.value)
                if key in self._seen:
                    continue
                self._seen.add(key)
                event = classify_job_event(job, message=job.error_message or "")
                if not event.is_important:
                    continue
                if self.manager.notify_event(event):
                    shown.append(event)
        return shown


def notifications_available() -> bool:
    """Whether a session bus is there at all.

    Used by the target script to tell "no notification server on this
    machine" apart from "PAM failed to notify".
    """
    return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))


__all__ = [
    "EXPIRE_TIMEOUT_MS",
    "FreedesktopNotifier",
    "JobCompletionWatcher",
    "NOTIFICATIONS_INTERFACE",
    "NOTIFICATIONS_PATH",
    "NOTIFICATIONS_SERVICE",
    "NotificationAction",
    "NotificationManager",
    "Notifier",
    "RecordingNotifier",
    "SentNotification",
    "notifications_available",
]
