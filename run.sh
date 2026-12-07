#!/usr/bin/env bash
set -euo pipefail

FEED="$1"
OUTDIR="$2"

node src/main.mjs "$FEED" "$OUTDIR"