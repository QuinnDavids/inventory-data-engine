#!/bin/bash
set -euo pipefail

if [ -d "$USPIRE_DATA_DIR/sources/dev" ]; then
  echo "Demo businesses already in $USPIRE_DATA_DIR/sources/dev; leaving them alone."
else
  echo "Making the dev demo businesses (seed 42) in $USPIRE_DATA_DIR/sources ..."
  "$UE_ENGINE_BIN" generate --seed 42 --profile dev
fi
mkdir -p "$USPIRE_DATA_DIR/alerts" "$USPIRE_OUTPUT_DIR"
