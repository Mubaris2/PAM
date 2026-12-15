"""A fake notification server, used to prove the round trip.

The real freedesktop notification server is a desktop service. This
module puts a small one on a **private** D-Bus session bus so that the
whole path — notify, then click the button, then be told — can be
exercised without a desktop.

It is a test helper, so it lives in ``tests/``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time

from jeepney import HeaderFields, Message, MessageType
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import Proxy, open_dbus_connection
from jeepney.wrappers import DBusAddress, new_signal


NOTIFICATION_BUS_NAME = "org.freedesktop.Notifications"
NOTIFICATION_PATH = "/org/freedesktop/Notifications"


class PrivateSessionBus:
    """A D-Bus session bus that belongs to this test alone.

    The desktop's own bus already has a notification server on it, so
    a fake server there would never be reached. This starts a bus of
    its own and points ``DBUS_SESSION_BUS_ADDRESS`` at it for the
    duration of the test.
    """

    def __init__(self):
        self._directory = None
        self._process = None
        self._previous = None

    def __enter__(self) -> "PrivateSessionBus":
        if shutil.which("dbus-daemon") is None:
            raise RuntimeError("dbus-daemon is not available")

        self._directory = tempfile.mkdtemp(prefix="pam-notify-bus-")
        config = os.path.join(self._directory, "session.conf")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(
                "<!DOCTYPE busconfig PUBLIC "
                '"-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN" '
                '"http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">\n'
                "<busconfig>\n"
                "  <type>session</type>\n"
                "  <listen>unix:tmpdir=/tmp</listen>\n"
                "  <policy context='default'>\n"
                "    <allow send_destination='*' eavesdrop='true'/>\n"
                "    <allow eavesdrop='true'/>\n"
                "    <allow own='*'/>\n"
                "  </policy>\n"
                "</busconfig>\n"
            )

        self._process = subprocess.Popen(
            ["dbus-daemon", "--nofork", "--print-address", f"--config-file={config}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        assert self._process.stdout is not None
        address = self._process.stdout.readline().strip()
        if not address:
            raise RuntimeError("The private D-Bus bus did not start")

        self._previous = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
        return self

    def __exit__(self, *exc) -> bool:
        if self._previous is None:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        else:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = self._previous

        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self._process.kill()
            self._process = None

        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._directory = None
        return False


class FakeNotificationServer:
    """A notification server that records what it was told.

    It owns its own connection and a receiver thread, and it can be
    asked to pretend that the user pressed a button.
    """

    def __init__(self, bus="SESSION"):
        self.bus = bus
        self.notifications: list[dict] = []
        self.capabilities = ["actions", "body"]
        self._connection = None
        self._next_id = 1
        self._stop = threading.Event()

    def __enter__(self) -> "FakeNotificationServer":
        self._connection = open_dbus_connection(bus=self.bus)
        bus_proxy = Proxy(message_bus, self._connection, timeout=5.0)
        bus_proxy.RequestName(NOTIFICATION_BUS_NAME, 4)
        bus_proxy.AddMatch(
            "type='signal',interface='org.freedesktop.Notifications',"
            f"member='Notify',path='{NOTIFICATION_PATH}'"
        )
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> bool:
        # The receive thread must be stopped *before* the socket is
        # closed. Closing a socket that another thread is blocked on in
        # ``select()`` is a crash, not an exception.
        self._stop.set()
        thread = getattr(self, "_thread", None)
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        return False

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                message = self._connection.receive(timeout=0.2)
            except Exception:
                # The connection was closed. Stop rather than spin.
                if self._stop.is_set():
                    return
                continue
            if self._stop.is_set():
                return
            if message.header.message_type is not MessageType.method_call:
                continue
            if self._stop.is_set():
                return
            member = message.header.fields.get(HeaderFields.member)
            if member == "Notify":
                self._handle_notify(message)
            elif member == "GetCapabilities":
                self._reply(message, (list(self.capabilities),), "as")

    def _handle_notify(self, message) -> None:
        body = list(message.body)
        self.notifications.append(
            {
                "summary": body[3],
                "body": body[4],
                "actions": list(body[5]),
            }
        )
        notification_id = self._next_id
        self._next_id += 1
        self._reply(message, (int(notification_id),), "u")

    def _reply(self, message, reply, signature: str = "") -> None:
        from jeepney.low_level import Header

        fields = {
            **message.header.fields,
            HeaderFields.reply_serial: message.header.serial,
            HeaderFields.destination: message.header.fields.get(
                HeaderFields.sender
            ),
        }
        if signature:
            fields[HeaderFields.signature] = signature
        header = Header(
            endianness=message.header.endianness,
            message_type=MessageType.method_return,
            flags=message.header.flags,
            protocol_version=message.header.protocol_version,
            body_length=0,
            serial=0,
            fields=fields,
        )
        self._connection.send(Message(header, reply))

    def invoke_action(self, notification_id: int, action_key: str) -> None:
        """Pretend the user pressed a button."""
        emitter = DBusAddress(
            NOTIFICATION_PATH,
            NOTIFICATION_BUS_NAME,
            "org.freedesktop.Notifications",
        )
        message = new_signal(
            emitter,
            "ActionInvoked",
            "us",
            (int(notification_id), str(action_key)),
        )
        self._connection.send(message)

    def wait_for_notification(self, timeout: float = 5.0) -> dict | None:
        """Wait until a notification has arrived."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.notifications:
                return self.notifications[-1]
            time.sleep(0.05)
        return None
