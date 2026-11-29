#!/bin/sh
# Start llama-server (llama.cpp) with one GGUF model, for an EdgeMind worker.
#
#   ./scripts/run_llama_server.sh models/qwen2.5-0.5b-instruct-q4_k_m.gguf [port] [slots]
#
# Environment: LLAMA_SERVER (path to the binary, default ~/llama.cpp/build/bin/llama-server),
#              LLAMA_THREADS (CPU threads, default: all cores), LLAMA_GPU_LAYERS (Jetson: 99).
# It listens on 127.0.0.1 only: the worker on the same device is its only client.
set -eu
MODEL=${1:?usage: $0 MODEL.gguf [port] [slots]}
PORT=${2:-8080}
SLOTS=${3:-1}   # requests processed at the same time (= worker "slots")
BIN=${LLAMA_SERVER:-$HOME/llama.cpp/build/bin/llama-server}

exec "$BIN" \
    --model "$MODEL" \
    --host 127.0.0.1 --port "$PORT" \
    --parallel "$SLOTS" \
    --ctx-size $((1024 * SLOTS)) \
    --threads "${LLAMA_THREADS:-$(nproc)}" \
    --n-gpu-layers "${LLAMA_GPU_LAYERS:-0}" \
    --temp 0
