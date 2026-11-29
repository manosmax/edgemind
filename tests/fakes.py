"""Test doubles shared by several test files."""


class FakeNode:
    """Stands in for common.mqtt.MqttNode and records every call, in order."""

    def __init__(self):
        self.calls = []
        self.handlers = {}

    def add_handler(self, topic_filter, handler):
        self.handlers[topic_filter] = handler

    def on(self, topic_filter, handler, qos=1):
        self.add_handler(topic_filter, handler)
        self.subscribe(topic_filter, qos)

    def subscribe(self, topic_filter, qos=1):
        self.calls.append(("sub", topic_filter))

    def unsubscribe(self, topic_filter):
        self.calls.append(("unsub", topic_filter))

    def publish(self, topic, msg, qos=0, retain=False):
        self.calls.append(("pub", topic, msg))

    def deliver(self, topic_filter, topic, msg):
        """Simulate an incoming message for the handler of `topic_filter`."""
        self.handlers[topic_filter](topic, msg.to_json())

    def published(self, cls=None, prefix=""):
        return [
            c[2] for c in self.calls
            if c[0] == "pub" and c[1].startswith(prefix) and (cls is None or isinstance(c[2], cls))
        ]  # fmt: skip
