#!/bin/sh
# Avvia PS5 Space Explorer (richiede Python 3.10+)
cd "$(dirname "$0")" && exec python3 -m ps5space "$@"
