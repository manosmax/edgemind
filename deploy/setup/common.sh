# Shared steps of the device setup scripts (sourced, not run directly).
# Debian / Raspberry Pi OS / Ubuntu (incl. Jetson Linux 18.04). Run as root.
set -eu

REPO="$(cd "$(dirname "$0")/../.." && pwd)"   # the cloned repository
APP=/opt/edgemind
ETC=/etc/edgemind

need_root() {
    [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
}

log() { printf '\n==> %s\n' "$*"; }

install_base() {
    log "installing system packages"
    apt-get update
    apt-get install -y --no-install-recommends git curl ca-certificates rsync chrony "$@"
    # Correct clocks matter: TLS certificates and latency measurements depend on them.
    systemctl enable --now chrony || true
}

create_user() {
    id edgemind >/dev/null 2>&1 || useradd --system --create-home \
        --home-dir /var/lib/edgemind-home --shell /usr/sbin/nologin edgemind
}

install_code() {
    log "copying the code to $APP and creating the Python 3.12 environment"
    mkdir -p "$APP"
    rsync -a --delete --exclude .git --exclude .venv --exclude certs --exclude data \
        --exclude models --exclude runs "$REPO/" "$APP/"
    mkdir -p "$APP/data" "$APP/models"
    chown -R edgemind:edgemind "$APP"
    if ! command -v uv >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
    fi
    # uv downloads Python 3.12 itself, also on systems that ship an older Python.
    sudo -u edgemind env HOME=/var/lib/edgemind-home UV_PYTHON_INSTALL_DIR="$APP/.python" \
        sh -c "cd $APP && uv sync --frozen --no-dev"
}

# install_certs BUNDLE_DIR FILE...   copy certificate files to /etc/edgemind/certs
install_certs() {
    bundle=$1; shift
    mkdir -p "$ETC/certs"
    for f in "$@"; do install -m 600 -o edgemind -g edgemind "$bundle/$f" "$ETC/certs/$f"; done
    chmod 644 "$ETC/certs/"*.crt
}

# write_env NAME   (content on stdin) -> /etc/edgemind/NAME.env, readable by edgemind only
write_env() {
    mkdir -p "$ETC"
    cat > "$ETC/$1.env"
    chown root:edgemind "$ETC/$1.env"
    chmod 640 "$ETC/$1.env"
}

# mqtt_env HOST CERTNAME   MQTT client settings for a service using certificate CERTNAME
mqtt_env() {
    cat <<ENV
MQTT_HOST=$1
MQTT_PORT=8883
MQTT_CA=$ETC/certs/ca.crt
MQTT_CERT=$ETC/certs/$2.crt
MQTT_KEY=$ETC/certs/$2.key
ENV
}

enable_units() {
    for unit in "$@"; do
        install -m 644 "$APP/deploy/systemd/$unit.service" /etc/systemd/system/
    done
    systemctl daemon-reload
    for unit in "$@"; do systemctl enable --now "$unit"; done
}

# install_mosquitto CONF ACL CERTFILES...  (run on Pi 2 and the cloud VM)
install_mosquitto() {
    conf=$1 acl=$2 bundle=$3; shift 3
    log "installing Mosquitto with TLS ($conf)"
    apt-get install -y mosquitto
    mkdir -p /etc/mosquitto/certs
    for f in "$@"; do install -m 600 -o mosquitto -g mosquitto "$bundle/$f" /etc/mosquitto/certs/; done
    install -m 600 -o mosquitto -g mosquitto "$APP/config/mosquitto/$acl" "/etc/mosquitto/$acl"
    # Same config as in Docker Compose, with the paths of the Debian package.
    sed -e "s|/mosquitto/certs/|/etc/mosquitto/certs/|g" \
        -e "s|/tmp/$acl|/etc/mosquitto/$acl|" \
        -e "s|address cloud-broker:8883|address ${CLOUD_HOST:-cloud-broker}:8883|" \
        "$APP/config/mosquitto/$conf" > /etc/mosquitto/mosquitto.conf
    systemctl restart mosquitto
    systemctl enable mosquitto
}

# build_llama [cuda]   build llama-server into /opt/llama.cpp (CPU, or CUDA if asked and possible)
build_llama() {
    log "building llama.cpp (llama-server)"
    apt-get install -y --no-install-recommends build-essential cmake
    [ -d /opt/llama.cpp ] || git clone https://github.com/ggml-org/llama.cpp /opt/llama.cpp
    cd /opt/llama.cpp
    git fetch --tags -q && git checkout -q "${LLAMA_CPP_REF:-master}"
    if [ "${1:-}" = cuda ] && cmake -B build-cuda -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=53 \
            -DCMAKE_CUDA_COMPILER=/usr/local/cuda/bin/nvcc -DLLAMA_CURL=OFF \
        && cmake --build build-cuda --target llama-server -j "$(nproc)"; then
        ln -sfn build-cuda build
        LLAMA_BUILD=cuda
    else
        [ "${1:-}" = cuda ] && echo "CUDA build failed: falling back to a CPU build"
        cmake -B build-cpu -DLLAMA_CURL=OFF
        cmake --build build-cpu --target llama-server -j "$(nproc)"
        ln -sfn build-cpu build
        LLAMA_BUILD=cpu
    fi
    cd - >/dev/null
    echo "llama-server: /opt/llama.cpp/build/bin/llama-server ($LLAMA_BUILD)"
}

get_model() {
    sudo -u edgemind "$APP/scripts/get_model.sh" "$1"
}
