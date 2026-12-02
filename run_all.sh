#!/usr/bin/env bash
# pull -> ingest -> digest (HTML + JSON by default). Usage: ./run_all.sh [config.yaml] [extra digest args]
# Open out/latest.html when it finishes. Pass --format md for Markdown.
# Informational only, not investment advice; never places orders.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CFG="${1:-$HERE/config.yaml}"; shift || true
PY="${PYTHON:-python3}"
[ -x "$HERE/.venv/bin/python" ] && PY="$HERE/.venv/bin/python"
cd "$HERE"
if [ "${SKIP_PULL:-0}" != "1" ]; then
  "$PY" scripts/tg_pull.py --config "$CFG" || { echo "ERROR: telegram pull failed; refusing to build a potentially stale digest (set SKIP_PULL=1 only for an intentional offline run)" >&2; exit 1; }
fi
INGEST_ARGS=(scripts/ingest.py --config "$CFG")
if [ "${PURGE_PDFS:-0}" = "1" ]; then
  INGEST_ARGS+=(--purge)
fi
"$PY" "${INGEST_ARGS[@]}" || { echo "ERROR: ingest failed" >&2; exit 1; }
"$PY" scripts/digest.py --config "$CFG" "$@"
