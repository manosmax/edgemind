#!/bin/sh
# Cloud VM (Ubuntu 22.04/24.04): cloud broker (bridge endpoint) + cloud service
# (archive, building reports) + llama-server with the larger model.
#   sudo ./deploy/setup/setup_cloud.sh ~/edgemind-bundle
# Open TCP port 8883 in the VM firewall for the edge broker. Nothing else is needed.
. "$(dirname "$0")/common.sh"
need_root
BUNDLE=${1:?usage: $0 BUNDLE_DIR}

install_base
create_user
install_code
install_mosquitto cloud.conf cloud.acl "$BUNDLE" ca.crt cloud-broker.crt cloud-broker.key
install_certs "$BUNDLE" ca.crt cloud.crt cloud.key

build_llama
get_model 1.5b

{ mqtt_env localhost cloud; echo "CLOUD_DB=/var/lib/edgemind/cloud.db"; } | write_env cloud
write_env llama <<ENV
LLAMA_MODEL=$APP/models/qwen2.5-1.5b-instruct-q4_k_m.gguf
LLAMA_SLOTS=3
LLAMA_SERVER=/opt/llama.cpp/build/bin/llama-server
LLAMA_GPU_LAYERS=0
ENV

enable_units edgemind-llama edgemind-cloud
log "done. Logs: journalctl -fu edgemind-cloud -u mosquitto"
