#!/usr/bin/env bash
set -euo pipefail

source .github/scripts/hosted-export-stage.sh
qualify_hosted_export HostedSessionExport 'HostedSessionExport ECHO_AFTER_ECHO_STOP_IDLE_DOWNLOADS_SAVE_CANCEL api=34 abi=x86_64' package
