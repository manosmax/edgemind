#!/bin/sh
# Jetson Nano: LLM worker. Tries a CUDA build of llama.cpp first, falls back to CPU.
#   sudo ./deploy/setup/setup_jetson.sh ~/edgemind-bundle <gateway host>
#
# JetPack 4.x is Ubuntu 18.04 with CUDA 10.2, gcc 7 and cmake 3.10. llama.cpp
# needs a newer cmake and gcc 8 (the newest gcc nvcc 10.2 accepts). Recent
# llama.cpp versions may no longer build with CUDA 10.2; then set an older
# version, e.g. LLAMA_CPP_REF=<tag> sudo -E ./deploy/setup/setup_jetson.sh ...
. "$(dirname "$0")/common.sh"
need_root
BUNDLE=${1:?usage: $0 BUNDLE_DIR GATEWAY_HOST}
GATEWAY_HOST=${2:?usage: $0 BUNDLE_DIR GATEWAY_HOST}

install_base gcc-8 g++-8 python3-pip
python3 -m pip install --upgrade "cmake<3.28"   # apt's cmake 3.10 is too old for llama.cpp
export PATH=/usr/local/bin:$PATH CC=gcc-8 CXX=g++-8 CUDAHOSTCXX=g++-8
create_user
install_code
install_certs "$BUNDLE" ca.crt jetson.crt jetson.key

build_llama cuda
get_model 0.5b

{ mqtt_env "$GATEWAY_HOST" jetson; echo "WORKER_CONFIG=jetson"; } | write_env worker
GPU_LAYERS=0
[ "$LLAMA_BUILD" = cuda ] && GPU_LAYERS=99   # whole model on the GPU
write_env llama <<ENV
LLAMA_MODEL=$APP/models/qwen2.5-0.5b-instruct-q4_k_m.gguf
LLAMA_SLOTS=1
LLAMA_SERVER=/opt/llama.cpp/build/bin/llama-server
LLAMA_THREADS=4
LLAMA_GPU_LAYERS=$GPU_LAYERS
ENV

enable_units edgemind-llama edgemind-worker
log "done ($LLAMA_BUILD build). Logs: journalctl -fu edgemind-worker -u edgemind-llama"
