#!/bin/sh
# Raspberry Pi 1: sensor simulator + LLM worker (llama.cpp on the CPU).
#   sudo ./deploy/setup/setup_pi1.sh ~/edgemind-bundle <gateway host, e.g. edgemind-pi2.local>
. "$(dirname "$0")/common.sh"
need_root
BUNDLE=${1:?usage: $0 BUNDLE_DIR GATEWAY_HOST}
GATEWAY_HOST=${2:?usage: $0 BUNDLE_DIR GATEWAY_HOST}

install_base
create_user
install_code
install_certs "$BUNDLE" ca.crt simulator.crt simulator.key pi1.crt pi1.key

log "downloading and preparing the dataset"
sudo -u edgemind sh -c "cd $APP && ./scripts/get_data.sh && .venv/bin/python -m simulator.dataset"

build_llama
get_model 0.5b

mqtt_env "$GATEWAY_HOST" simulator | write_env simulator
{ mqtt_env "$GATEWAY_HOST" pi1; echo "WORKER_CONFIG=pi1"; } | write_env worker
write_env llama <<ENV
LLAMA_MODEL=$APP/models/qwen2.5-0.5b-instruct-q4_k_m.gguf
LLAMA_SLOTS=1
LLAMA_SERVER=/opt/llama.cpp/build/bin/llama-server
LLAMA_THREADS=4
LLAMA_GPU_LAYERS=0
ENV

enable_units edgemind-llama edgemind-worker edgemind-simulator
log "done. Logs: journalctl -fu edgemind-worker -u edgemind-simulator"
