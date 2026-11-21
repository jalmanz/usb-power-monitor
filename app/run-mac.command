#!/bin/bash
# Double-click to start Sump Pump Monitor from source (after the one-time setup in README.md).
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python -m sump_monitor "$@"
