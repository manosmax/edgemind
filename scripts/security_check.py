"""Show the security rules in action (for the demo): TLS, certificates, ACLs, token.

    uv run python scripts/security_check.py [--broker localhost] [--gateway https://localhost:8000]

Every line prints what was tried, what is expected, and what happened.
"""

from __future__ import annotations

import argparse
import ssl
import time
from pathlib import Path

import httpx
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

ROOT = Path(__file__).resolve().parent.parent


class Client:
    """A test MQTT client with one identity (certificate, or username/password)."""

    def __init__(self, args, cert: str | None = None, websocket=False, user=None, password=None):
        self.result = "no answer"
        self.acks: dict[int, str] = {}
        name = cert or user or "anonymous"
        transport = "websockets" if websocket else "tcp"
        client_id = f"check-{name}-{time.time_ns() % 9999}"
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=client_id,
                        protocol=mqtt.MQTTv5, transport=transport)  # fmt: skip
        certs = args.certs
        c.tls_set(str(certs / "ca.crt"),
                  str(certs / f"{cert}.crt") if cert else None,
                  str(certs / f"{cert}.key") if cert else None)  # fmt: skip
        if user:
            c.username_pw_set(user, password)
        c.on_connect = lambda cl, u, f, rc, p: setattr(self, "result", str(rc))
        c.on_publish = lambda cl, u, mid, rc, p: self.acks.__setitem__(mid, str(rc))
        # With TLS 1.3 the broker checks the client certificate after the handshake
        # and then simply closes the connection: no CONNACK, only a disconnect.
        c.on_disconnect = lambda cl, u, f, rc, p: (
            self.result == "no answer" and setattr(self, "result", "refused (connection closed)")
        )
        try:
            c.connect(args.broker, 9001 if websocket else 8883, 5)
            c.loop_start()
            time.sleep(1)
        except (ssl.SSLError, OSError) as exc:
            self.result = f"refused ({type(exc).__name__})"
        self.c = c

    def publish(self, topic: str) -> str:
        mid = self.c.publish(topic, b"{}", qos=1).mid
        time.sleep(0.5)
        return self.acks.get(mid, "no answer")


def check(what: str, expected: str, got: str) -> None:
    ok = expected.lower() in got.lower()
    print(f"[{'ok' if ok else 'UNEXPECTED'}] {what:55} expected: {expected:15} got: {got}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--broker", default="localhost")
    p.add_argument("--gateway", default="https://localhost:8000")
    p.add_argument("--certs", type=Path, default=ROOT / "certs")
    args = p.parse_args()
    password = (args.certs / "dashboard_password").read_text().strip()
    token = (args.certs / "api_token").read_text().strip()

    print("MQTT authentication (port 8883 needs a client certificate):")
    check("connect without a client certificate", "refused", Client(args).result)
    check("connect as worker mock-1 (its certificate)", "success", Client(args, "mock-1").result)
    check("dashboard login on WebSocket, wrong password", "not authorized",
          Client(args, websocket=True, user="dashboard", password="wrong").result)  # fmt: skip
    check("dashboard login on WebSocket, right password", "success",
          Client(args, websocket=True, user="dashboard", password=password).result)  # fmt: skip

    print("\nMQTT authorisation (ACL, per certificate identity):")
    worker, gateway, sim = (
        Client(args, "mock-1"),
        Client(args, "gateway"),
        Client(args, "simulator"),
    )
    dash = Client(args, websocket=True, user="dashboard", password=password)
    check("gateway publishes a job on jobs/high", "success", gateway.publish("jobs/high"))
    check(
        "worker mock-1 publishes a job on jobs/high", "not authorized", worker.publish("jobs/high")
    )
    check("simulator publishes a job on jobs/low", "not authorized", sim.publish("jobs/low"))
    check("worker mock-1 publishes a result", "success", worker.publish("results/check"))
    check("worker mock-1 fakes the status of mock-2", "not authorized",
          worker.publish("workers/mock-2/status"))  # fmt: skip
    check("worker mock-1 fakes a sensor reading", "not authorized",
          worker.publish("telemetry/1/1-A/temperature"))  # fmt: skip
    check("dashboard (read-only) publishes anything", "not authorized",
          dash.publish("gateway/status"))  # fmt: skip

    print("\nREST API (HTTPS, bearer token):")
    http = httpx.Client(verify=str(args.certs / "ca.crt"), timeout=10)
    check("GET /status without token", "401", str(http.get(f"{args.gateway}/status").status_code))
    bad = http.get(f"{args.gateway}/status", headers={"Authorization": "Bearer wrong"})
    check("GET /status with a wrong token", "401", str(bad.status_code))
    good = http.get(f"{args.gateway}/status", headers={"Authorization": f"Bearer {token}"})
    check("GET /status with the token", "200", str(good.status_code))
    try:
        httpx.get(args.gateway.replace("https://", "http://") + "/healthz", timeout=3)
        plain = "answered"
    except httpx.HTTPError as exc:
        plain = f"refused ({type(exc).__name__})"
    check("plain HTTP instead of HTTPS", "refused", plain)


if __name__ == "__main__":
    main()
