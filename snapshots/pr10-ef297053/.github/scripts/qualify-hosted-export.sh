#!/usr/bin/env bash
set -euo pipefail

source .github/scripts/hosted-export-stage.sh
qualify_hosted_export HostedExport 'HostedExport COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL api=34 abi=x86_64 font=2.0 saf-process=pass' pair
