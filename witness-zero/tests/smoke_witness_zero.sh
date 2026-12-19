#!/usr/bin/env bash
# Smoke test: validator/bridge/stratum unit tests.
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$REPO_ROOT"
python3 -m unittest discover -s tests -p 'test_*.py' -v
REPO_ROOT="$REPO_ROOT" bash tests/smoke_deploy_spark.sh
echo "Witness-Zero smoke tests passed."
