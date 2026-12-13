#!/usr/bin/env bash
# Kept for the reports' instructions: same as `./replicate.sh verify` (no API keys needed).
exec "$(cd "$(dirname "$0")" && pwd)/replicate.sh" verify "$@"
