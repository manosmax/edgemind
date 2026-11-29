# Running EdgeMind on the real devices

Target: Raspberry Pi OS 64-bit (Bookworm) on both Pis, JetPack 4.6 (Ubuntu 18.04)
on the Jetson Nano, Ubuntu 22.04/24.04 on the cloud VM. All devices need internet
access during setup (packages, uv, llama.cpp, model download).

Host names used below (replace with yours): `edgemind-pi1.local`,
`edgemind-pi2.local`, `edgemind-jetson.local`, and the cloud VM's public DNS
name `my-vm.example.org`.

## 1. Cloud VM (create it yourself)

Any small VM works (2 vCPU, 4 GB RAM is enough for the 1.5B model at Q4).
Open **TCP 8883** in its firewall / security group, only for the edge broker
(ideally only from your building's public IP). Nothing else must be reachable.

## 2. Certificates (on the laptop)

The broker and HTTPS certificates must contain the names the clients use:

```sh
EDGE_SANS="DNS:edgemind-pi2.local,IP:192.168.1.20" \
GATEWAY_SANS="DNS:edgemind-pi2.local,IP:192.168.1.20" \
CLOUD_SANS="DNS:my-vm.example.org" \
FORCE=1 ./scripts/make_certs.sh

for d in pi1 pi2 jetson cloud; do ./scripts/pack_device.sh $d; done
scp -r certs/bundles/pi1    pi@edgemind-pi1.local:~/edgemind-bundle
scp -r certs/bundles/pi2    pi@edgemind-pi2.local:~/edgemind-bundle
scp -r certs/bundles/jetson user@edgemind-jetson.local:~/edgemind-bundle
scp -r certs/bundles/cloud  ubuntu@my-vm.example.org:~/edgemind-bundle
```

Each bundle holds the CA certificate plus only that device's own keys.
`FORCE=1` creates a new CA: run it once, before setting up the devices.

## 3. Set up each device (in this order)

On every device: `git clone https://github.com/manosmax/edgemind && cd edgemind`, then:

| Device | Command | Takes |
|---|---|---|
| Cloud VM | `sudo ./deploy/setup/setup_cloud.sh ~/edgemind-bundle` | ~10 min (llama.cpp build, 1.1 GB model) |
| Pi 2 | `sudo ./deploy/setup/setup_pi2.sh ~/edgemind-bundle my-vm.example.org` | ~5 min |
| Pi 1 | `sudo ./deploy/setup/setup_pi1.sh ~/edgemind-bundle edgemind-pi2.local` | ~20 min (dataset, llama.cpp build) |
| Jetson Nano | `sudo ./deploy/setup/setup_jetson.sh ~/edgemind-bundle edgemind-pi2.local` | ~30-60 min (CUDA build attempt) |

What the scripts do: install packages and `chrony` (clock sync: TLS and latency
measurements need correct clocks), create the `edgemind` system user, copy the
code to `/opt/edgemind`, create a Python 3.12 environment with uv, install the
certificates in `/etc/edgemind/certs` (Mosquitto's in `/etc/mosquitto/certs`), write
one env file per service in `/etc/edgemind/`, build `llama-server` in
`/opt/llama.cpp`, download the model, install and start the systemd units.

### Jetson Nano notes

JetPack 4.x ships CUDA 10.2, gcc 7 and cmake 3.10. The script installs gcc-8 and a
newer cmake and tries a CUDA build (`sm_53`). Recent llama.cpp versions may not
compile with CUDA 10.2 any more; the script then builds for the CPU and the worker
still works (slower). To try an older llama.cpp version with CUDA:

```sh
sudo LLAMA_CPP_REF=<tag-or-commit> ./deploy/setup/setup_jetson.sh ~/edgemind-bundle edgemind-pi2.local
```

Check which build is used: `journalctl -u edgemind-llama | grep -i cuda`. With a
working CUDA build you can raise `slots` in `config/workers/jetson.yaml` and
`LLAMA_SLOTS` in `/etc/edgemind/llama.env` to 2.

## 4. Check

- Pi 2: `journalctl -fu edgemind-gateway -o cat` shows `worker_online worker=pi1`
  and `worker=jetson`, then `release` / `result` lines.
- Cloud: `journalctl -fu edgemind-cloud -o cat` shows `archive new=...`.
- Broker: `journalctl -u mosquitto | grep bridge` shows the bridge connected.
- Laptop: import `certs/ca.crt` in the browser, open
  `https://edgemind-pi2.local:8000`, paste `certs/api_token`.
- From the laptop: `uv run python scripts/security_check.py --broker edgemind-pi2.local --gateway https://edgemind-pi2.local:8000`
  (needs the `admin`, `mock-1`, `gateway`, `simulator` certificates from `certs/`).

## Services

| Unit | Device | Env file |
|---|---|---|
| `mosquitto` | Pi 2, cloud | `/etc/mosquitto/mosquitto.conf` |
| `edgemind-gateway` | Pi 2 | `/etc/edgemind/gateway.env` |
| `edgemind-simulator` | Pi 1 | `/etc/edgemind/simulator.env` |
| `edgemind-llama` | Pi 1, Jetson, cloud | `/etc/edgemind/llama.env` |
| `edgemind-worker` | Pi 1, Jetson | `/etc/edgemind/worker.env` |
| `edgemind-cloud` | cloud | `/etc/edgemind/cloud.env` |

Update the code on a device: `git pull` in the clone, then run its setup script
again (it is safe to re-run), or copy changed files to `/opt/edgemind` and
`sudo systemctl restart edgemind-<service>`.

## Throughput tests with the tiny models

`config/workers/tiny-stories.yaml` runs a worker against llama-server loaded with
the 15M / 110M "stories" models: the answers are meaningless, but the requests are
very fast, which stresses the scheduler. On a worker device:

```sh
sudo systemctl stop edgemind-worker edgemind-llama
sudo -u edgemind /opt/edgemind/scripts/run_llama_server.sh /path/to/stories15M.gguf &
sudo -u edgemind sh -c 'set -a; . /etc/edgemind/worker.env; cd /opt/edgemind &&
    .venv/bin/python -m worker --config config/workers/tiny-stories.yaml'
```

Afterwards: stop both with Ctrl+C / `kill %1` and `sudo systemctl start edgemind-llama edgemind-worker`.
