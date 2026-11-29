"""Small wrapper around paho-mqtt 2.x used by every component.

What it adds on top of paho:
- re-subscribes automatically after a reconnect,
- dispatches each incoming message to the handler registered for its topic filter,
- publishes pydantic messages directly,
- logs connect / disconnect in the common log format.

paho runs its network loop in a background thread (loop_start), so handlers are
called from that thread. Handlers must be quick; long work goes to other threads.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from common.config import MqttSettings
from common.logging_setup import kv
from common.schemas import Message

Handler = Callable[[str, bytes], None]  # handler(topic, payload)


def strip_share(topic_filter: str) -> str:
    """'$share/group/jobs/+' -> 'jobs/+' (messages arrive on the plain topic)."""
    if topic_filter.startswith("$share/"):
        return topic_filter.split("/", 2)[2]
    return topic_filter


def topic_matches(topic_filter: str, topic: str) -> bool:
    return mqtt.topic_matches_sub(strip_share(topic_filter), topic)


class MqttNode:
    def __init__(
        self,
        client_id: str,
        settings: MqttSettings,
        will: tuple[str, bytes] | None = None,
        logger: logging.Logger | None = None,
    ):
        self.client_id = client_id
        self.settings = settings
        self.log = logger or logging.getLogger("mqtt")
        self.connected = threading.Event()
        self._subs: dict[str, int] = {}  # topic filter -> qos, re-sent on every connect
        self._handlers: list[tuple[str, Handler]] = []
        self._lock = threading.Lock()

        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv5)
        if settings.ca:
            c.tls_set(ca_certs=settings.ca, certfile=settings.cert, keyfile=settings.key)
        if settings.username:
            c.username_pw_set(settings.username, settings.password)
        if will:
            # Last Will: the broker publishes this (retained) if we vanish without a
            # clean disconnect, e.g. the device is unplugged.
            c.will_set(will[0], will[1], qos=1, retain=True)
        c.reconnect_delay_set(min_delay=1, max_delay=10)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        self.client = c

    # ----- lifecycle -----

    def start(self) -> None:
        """Connect in the background; paho keeps retrying until the broker is up."""
        s = self.settings
        self.log.info(kv("mqtt_connecting", host=s.host, port=s.port, tls=bool(s.ca)))
        self.client.connect_async(s.host, s.port, keepalive=s.keepalive, clean_start=True)
        self.client.loop_start()

    def wait_connected(self, timeout: float = 30) -> bool:
        return self.connected.wait(timeout)

    def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()

    # ----- subscribe / publish -----

    def add_handler(self, topic_filter: str, handler: Handler) -> None:
        with self._lock:
            self._handlers.append((topic_filter, handler))

    def subscribe(self, topic_filter: str, qos: int = 1) -> None:
        with self._lock:
            self._subs[topic_filter] = qos
        if self.connected.is_set():
            self.client.subscribe(topic_filter, qos)

    def unsubscribe(self, topic_filter: str) -> None:
        with self._lock:
            self._subs.pop(topic_filter, None)
        if self.connected.is_set():
            self.client.unsubscribe(topic_filter)

    def on(self, topic_filter: str, handler: Handler, qos: int = 1) -> None:
        """Register a handler and subscribe to its filter."""
        self.add_handler(topic_filter, handler)
        self.subscribe(topic_filter, qos)

    def publish(
        self, topic: str, msg: Message | bytes | str, qos: int = 0, retain: bool = False
    ) -> mqtt.MQTTMessageInfo:
        payload = msg.to_json() if isinstance(msg, Message) else msg
        return self.client.publish(topic, payload, qos=qos, retain=retain)

    # ----- paho callbacks (network thread) -----

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.log.error(kv("mqtt_connect_failed", reason=str(reason_code)))
            return
        self.log.info(kv("mqtt_connected", client=self.client_id))
        with self._lock:
            subs = list(self._subs.items())
        for topic_filter, qos in subs:
            client.subscribe(topic_filter, qos)
        self.connected.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected.clear()
        level = logging.WARNING if reason_code.is_failure else logging.INFO
        self.log.log(level, kv("mqtt_disconnected", reason=str(reason_code)))

    def _on_message(self, client, userdata, message: mqtt.MQTTMessage):
        with self._lock:
            handlers = [h for f, h in self._handlers if topic_matches(f, message.topic)]
        for handler in handlers:
            try:
                handler(message.topic, message.payload)
            except Exception:  # never let one bad message kill the network thread
                self.log.exception(kv("handler_error", topic=message.topic))
