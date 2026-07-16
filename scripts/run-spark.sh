#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
available_kib=$(grep '^MemAvailable:' /proc/meminfo | tr -s ' ' | cut -d' ' -f2)
minimum_kib=$((5 * 1024 * 1024))
if (( available_kib < minimum_kib )); then
  printf 'Spark run requires at least 5 GiB available memory; found %s KiB.\n' "$available_kib" >&2
  exit 2
fi

uv sync --group spark
SPARK_DRIVER_MEMORY=${SPARK_DRIVER_MEMORY:-3g} uv run company-resolver-batch resolve --backend spark --master local[8]
