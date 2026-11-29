#!/bin/sh
# Collect the certificates/secrets ONE device needs into certs/bundles/<device>/,
# to copy to that device (scp -r certs/bundles/pi1 pi@pi1:~/edgemind-bundle).
# A device never receives another device's private key or the CA key.
#
#   ./scripts/pack_device.sh pi1|pi2|jetson|cloud
set -eu
DEV=${1:?usage: $0 pi1|pi2|jetson|cloud}
CERTS="$(cd "$(dirname "$0")/.." && pwd)/certs"
OUT="$CERTS/bundles/$DEV"
case "$DEV" in
    pi1)    NAMES="simulator pi1" ;;
    pi2)    NAMES="edge-broker edge-bridge gateway gateway-https" ;;
    jetson) NAMES="jetson" ;;
    cloud)  NAMES="cloud-broker cloud" ;;
    *) echo "unknown device: $DEV"; exit 1 ;;
esac
rm -rf "$OUT"
mkdir -p "$OUT"
chmod 700 "$OUT"
cp "$CERTS/ca.crt" "$OUT/"
for n in $NAMES; do cp "$CERTS/$n.crt" "$CERTS/$n.key" "$OUT/"; done
if [ "$DEV" = pi2 ]; then
    cp "$CERTS/passwd" "$CERTS/api_token" "$CERTS/dashboard_password" "$OUT/"
fi
echo "bundle for $DEV: $OUT"
ls "$OUT"
