#!/usr/bin/env bash
# Smoke tests for scripts/audit_workflow_sha_pins.sh.
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
AUDIT_SCRIPT="${AUDIT_SCRIPT:-${REPO_ROOT}/scripts/audit_workflow_sha_pins.sh}"
SHA="11bd71901bbe5b1630ceea73d27597364c9af683"

run_case() {
  # $1 name, $2 expect (pass|fail), $3 workflow body
  local name="$1" expect="$2" body="$3" tmp rc
  tmp="$(mktemp -d)"
  mkdir -p "${tmp}/.github/workflows"
  printf '%s\n' "$body" >"${tmp}/.github/workflows/ci.yml"
  set +e
  REPO_ROOT="$tmp" WORKFLOW_DIR="${tmp}/.github/workflows" \
    bash "$AUDIT_SCRIPT" >"${tmp}/out.log" 2>&1
  rc=$?
  set -e
  rm -rf "$tmp"
  if [[ "$expect" == "pass" && $rc -ne 0 ]]; then
    echo "FAIL audit smoke [$name]: expected pass, got rc=$rc" >&2
    return 1
  fi
  if [[ "$expect" == "fail" && $rc -eq 0 ]]; then
    echo "FAIL audit smoke [$name]: expected failure, audit passed" >&2
    return 1
  fi
  echo "PASS audit smoke [$name]"
}

run_case "step pinned" pass \
"jobs:
  gate:
    steps:
      - uses: actions/checkout@${SHA} # v4.2.2"
run_case "step unpinned tag" fail \
"jobs:
  gate:
    steps:
      - uses: actions/checkout@v4 # v4.2.2"
run_case "step missing version comment" fail \
"jobs:
  gate:
    steps:
      - uses: actions/checkout@${SHA}"
run_case "version comment missing v" fail \
"jobs:
  gate:
    steps:
      - uses: actions/checkout@${SHA} # 4.2.2"
run_case "job-level reusable pinned" pass \
"jobs:
  call:
    uses: octo-org/octo-repo/.github/workflows/reusable.yml@${SHA} # v1.0.0"
run_case "placeholder" fail \
"jobs:
  gate:
    steps:
      - uses: actions/checkout@<40-char-v4-sha> # v4.2.2"
run_case "docker unpinned" fail \
"jobs:
  gate:
    steps:
      - uses: docker://alpine:3.8"
run_case "docker digest pinned" pass \
"jobs:
  gate:
    steps:
      - uses: docker://alpine@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
run_case "local action" pass \
"jobs:
  gate:
    steps:
      - uses: ./.github/actions/local"
echo "Workflow audit smoke tests passed."
