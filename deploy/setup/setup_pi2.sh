#!/bin/sh
# Raspberry Pi 2: edge broker (Mosquitto, TLS, bridge to the cloud) + gateway
# (admission control, REST API over HTTPS, dashboard).
#   sudo ./deploy/setup/setup_pi2.sh ~/edgemind-bundle <cloud VM host>
. "$(dirname "$0")/common.sh"
need_root
BUNDLE=${1:?usage: $0 BUNDLE_DIR CLOUD_HOST}
CLOUD_HOST=${2:?usage: $0 BUNDLE_DIR CLOUD_HOST}

install_base
create_user
install_code
install_mosquitto edge.conf edge.acl "$BUNDLE" \
    ca.crt edge-broker.crt edge-broker.key edge-bridge.crt edge-bridge.key passwd
install_certs "$BUNDLE" ca.crt gateway.crt gateway.key gateway-https.crt gateway-https.key

{ mqtt_env localhost gateway; cat <<ENV
EDGEMIND_API_TOKEN=$(cat "$BUNDLE/api_token")
DASHBOARD_MQTT_PASSWORD=$(cat "$BUNDLE/dashboard_password")
GATEWAY_TLS_CERT=$ETC/certs/gateway-https.crt
GATEWAY_TLS_KEY=$ETC/certs/gateway-https.key
PREPROCESS_PROCESSES=4
ENV
} | write_env gateway

enable_units edgemind-gateway
log "done. Dashboard: https://$(hostname).local:8000  Logs: journalctl -fu edgemind-gateway -u mosquitto"
