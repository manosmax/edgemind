#!/bin/sh
# Download a GGUF model into models/ (git-ignored).
#
#   ./scripts/get_model.sh            Qwen2.5-0.5B-Instruct Q4_K_M (~490 MB, edge default)
#   ./scripts/get_model.sh 1.5b       Qwen2.5-1.5B-Instruct Q4_K_M (~1.1 GB, cloud default)
#
# Both models: Apache-2.0 licence, https://huggingface.co/Qwen
set -eu
DIR="$(cd "$(dirname "$0")/.." && pwd)/models"
mkdir -p "$DIR"
case "${1:-0.5b}" in
    0.5b) FILE=qwen2.5-0.5b-instruct-q4_k_m.gguf; REPO=Qwen/Qwen2.5-0.5B-Instruct-GGUF ;;
    1.5b) FILE=qwen2.5-1.5b-instruct-q4_k_m.gguf; REPO=Qwen/Qwen2.5-1.5B-Instruct-GGUF ;;
    *) echo "usage: $0 [0.5b|1.5b]"; exit 1 ;;
esac
if [ -s "$DIR/$FILE" ]; then
    echo "already present: models/$FILE"
else
    echo "downloading $FILE"
    curl -fL --retry 3 --progress-bar -o "$DIR/$FILE.part" "https://huggingface.co/$REPO/resolve/main/$FILE"
    mv "$DIR/$FILE.part" "$DIR/$FILE"
fi
echo "ok: models/$FILE"
