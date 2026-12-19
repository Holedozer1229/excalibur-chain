#!/usr/bin/env bash
# Witness-Zero CI release-gate, tamper-matrix, and self-verifying
# attestation harness.
# Modes:
#   gate             - pre-gate hygiene, RO snapshot check (required),
#                      workflow audit, artifact + module-manifest
#                      checksums, self-test, audit smoke tests, smoke test
#   tamper-matrix    - 21-case script tamper checks across SMOKE_TEST_SCRIPT,
#                      WORKFLOW_AUDIT_SCRIPT, and WORKFLOW_AUDIT_TESTS plus
#                      attestation & self-verifying sidecar checks
#   ro-mismatch-smoke- gate must reject a drifted RO snapshot
#   all              - gate, tamper-matrix, ro-mismatch-smoke
# Default mode is `gate` (never `all`: a tamper fixture invoking this
# script without a mode must not recurse into the matrix).
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
BUILD_DIR="${BUILD_DIR:-${REPO_ROOT}/build}"
PYZ_PATH="${PYZ_PATH:-${BUILD_DIR}/witness-zero.pyz}"
PYZ_SHA_PATH="${PYZ_SHA_PATH:-${PYZ_PATH}.sha256}"
MODULES_SHA_PATH="${MODULES_SHA_PATH:-${REPO_ROOT}/wz_modules.sha256}"
RO_SHA_PATH="${RO_SHA_PATH:-${BUILD_DIR}/wz_modules.sha256.ro}"
WORKFLOW_AUDIT_SCRIPT="${WORKFLOW_AUDIT_SCRIPT:-${REPO_ROOT}/scripts/audit_workflow_sha_pins.sh}"
WORKFLOW_AUDIT_TESTS="${WORKFLOW_AUDIT_TESTS:-${REPO_ROOT}/tests/smoke_workflow_sha_audit.sh}"
SMOKE_TEST_SCRIPT="${SMOKE_TEST_SCRIPT:-${REPO_ROOT}/tests/smoke_witness_zero.sh}"

MODE="${1:-gate}"
FAIL_ON_SKIP="${FAIL_ON_SKIP:-0}"
SUMMARY_JSON_PATH="${SUMMARY_JSON_PATH:-}"
SUMMARY_SHA256_PATH="${SUMMARY_SHA256_PATH:-}"
SIGN_CMD="${SIGN_CMD:-}"

PASS_COUNT=0
SKIP_COUNT=0
FAIL_COUNT=0
SKIPPED_CASES=()
FAILED_CASES=()
CASE_RECORDS=()

parse_bool_flag() {
  local raw="${1:-0}"
  case "${raw,,}" in
    1|true|yes|on) return 0 ;;
    0|false|no|off|"") return 1 ;;
    *)
      printf 'Invalid FAIL_ON_SKIP value: %s (expected 0/1/true/false)\n' "$raw" >&2
      return 2
      ;;
  esac
}

read_nlink() {
  if stat -c '%h' "$1" >/dev/null 2>&1; then stat -c '%h' "$1";
  else stat -f '%l' "$1"; fi
}

read_mode_octal() {
  if stat -c '%a' "$1" >/dev/null 2>&1; then stat -c '%a' "$1";
  else stat -f '%Lp' "$1"; fi
}

read_owner_uid() {
  if stat -c '%u' "$1" >/dev/null 2>&1; then stat -c '%u' "$1";
  else stat -f '%u' "$1"; fi
}

read_full_mode_octal() {
  local raw=""
  raw="$(read_mode_octal "$1" 2>/dev/null || true)"
  [[ -n "$raw" ]] || return 1
  printf '%04o\n' "$((8#$raw))"
}

assert_special_mode_persisted() {
  local actual_octal=""
  actual_octal="$(read_full_mode_octal "$1" 2>/dev/null || true)"
  [[ "$actual_octal" == "$2" ]]
}

sha256_file_hex() {
  local path="$1" digest=""
  if command -v sha256sum >/dev/null 2>&1; then
    digest="$(sha256sum "$path" | awk '{print tolower($1)}')"
  elif command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256 "$path" | awk '{print tolower($1)}')"
  elif command -v openssl >/dev/null 2>&1; then
    digest="$(openssl dgst -sha256 "$path" | awk '{print tolower($NF)}')"
  else
    printf 'CI gate failed: no SHA-256 tool available\n' >&2
    return 1
  fi
  if ! [[ "$digest" =~ ^[0-9a-f]{64}$ ]]; then
    printf 'CI gate failed: invalid SHA-256 digest computed for %s\n' "$path" >&2
    return 1
  fi
  printf '%s\n' "$digest"
}

verify_checksum_file() {
  local manifest_path="$1" workdir="$2"
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "$workdir" && sha256sum -c "$manifest_path")
  elif command -v shasum >/dev/null 2>&1; then
    (cd "$workdir" && shasum -a 256 -c "$manifest_path")
  else
    local expected actual rel_target
    expected="$(awk 'NR==1 {print tolower($1)}' "$manifest_path")"
    rel_target="$(awk 'NR==1 {print $2}' "$manifest_path")"
    actual="$(sha256_file_hex "${workdir}/${rel_target}")"
    [[ "$expected" == "$actual" ]]
  fi
}

assert_pre_gate_file_hygiene() {
  local path="$1" nlink mode_octal mode_val owner
  if [[ -L "$path" ]]; then
    printf 'CI gate failed: required file must not be a symlink: %s\n' "$path" >&2
    return 1
  fi
  if [[ ! -f "$path" ]]; then
    printf 'CI gate failed: missing required file: %s\n' "$path" >&2
    return 1
  fi
  nlink="$(read_nlink "$path" 2>/dev/null || true)"
  if [[ -z "$nlink" ]] || (( nlink != 1 )); then
    printf "CI gate failed: expected nlink == 1 for %s, got '%s'\n" \
      "$path" "${nlink:-unknown}" >&2
    return 1
  fi
  owner="$(read_owner_uid "$path" 2>/dev/null || true)"
  if [[ -z "$owner" || "$owner" != "$(id -u)" ]]; then
    printf 'CI gate failed: %s not owned by invoking user (owner %s)\n' \
      "$path" "${owner:-unknown}" >&2
    return 1
  fi
  mode_octal="$(read_mode_octal "$path" 2>/dev/null || true)"
  if [[ -z "$mode_octal" ]]; then
    printf 'CI gate failed: unable to determine mode bits for %s\n' "$path" >&2
    return 1
  fi
  # Full mode value: special bits included. Masking with 0777 here was
  # the original bug -- it made the 07000 test below dead code.
  mode_val=$((8#$mode_octal))
  if (( (mode_val & 022) != 0 )); then
    printf 'CI gate failed: %s has group/world write bits set (%04o)\n' \
      "$path" "$mode_val" >&2
    return 1
  fi
  if (( (mode_val & 07000) != 0 )); then
    printf 'CI gate failed: %s has unexpected special mode bits (%04o)\n' \
      "$path" "$mode_val" >&2
    return 1
  fi
}

assert_under_repo_root() {
  python3 - "$REPO_ROOT" "$1" <<'PY'
import os, sys
root = os.path.realpath(sys.argv[1])
path = os.path.realpath(sys.argv[2])
if os.path.commonpath([root, path]) != root:
    print(f"CI gate failed: path escapes REPO_ROOT: {sys.argv[2]}", file=sys.stderr)
    raise SystemExit(1)
PY
}

assert_ro_snapshot_matches_manifest() {
  local live_hash ro_hash
  live_hash="$(sha256_file_hex "$MODULES_SHA_PATH")" || return 1
  ro_hash="$(sha256_file_hex "$RO_SHA_PATH")" || return 1
  if [[ "$live_hash" != "$ro_hash" ]]; then
    printf 'CI gate failed: RO snapshot digest mismatch (%s=%s != %s=%s)\n' \
      "$RO_SHA_PATH" "$ro_hash" "$MODULES_SHA_PATH" "$live_hash" >&2
    return 1
  fi
}

record_case() { CASE_RECORDS+=("$1|$2|$3|$4|$5"); }

record_fail() {
  FAIL_COUNT=$((FAIL_COUNT + 1))
  FAILED_CASES+=("$1 ($4)")
  record_case "$1" "$2" "$3" "FAIL" "$4"
  printf 'FAIL [%s]: %s\n' "$1" "$4" >&2
}

record_skip() {
  SKIP_COUNT=$((SKIP_COUNT + 1))
  SKIPPED_CASES+=("$1 ($4)")
  record_case "$1" "$2" "$3" "SKIP" "$4"
  printf 'SKIP [%s]: %s\n' "$1" "$4"
}

record_pass() {
  PASS_COUNT=$((PASS_COUNT + 1))
  record_case "$1" "$2" "$3" "PASS" "rejected before execution"
  printf 'PASS [%s]\n' "$1"
}

write_attestation_summary() {
  local out_path="$1" sha_path="$2" fail_on_skip_enabled="$3" gate_exit_code="$4"
  local parent_dir sha_parent tmp_out tmp_sha digest target_label gate_digest
  [[ -n "$out_path" ]] || return 0
  [[ -z "$sha_path" ]] && sha_path="${out_path}.sha256"
  if [[ -L "$out_path" || -L "$sha_path" ]]; then
    printf 'Refusing to write attestation to symlink\n' >&2
    return 1
  fi
  parent_dir="$(dirname "$out_path")"
  sha_parent="$(dirname "$sha_path")"
  if [[ -L "$parent_dir" || ! -d "$parent_dir" || -L "$sha_parent" || ! -d "$sha_parent" ]]; then
    printf 'Invalid parent directory for attestation summary/sidecar\n' >&2
    return 1
  fi
  gate_digest="$(sha256_file_hex "${BASH_SOURCE[0]}")" || return 1
  tmp_out="$(mktemp "${parent_dir}/.wz_tamper_summary.XXXXXX")"
  if ! GATE_SCRIPT_PATH="${BASH_SOURCE[0]}" GATE_SCRIPT_SHA256="$gate_digest" \
      python3 - "$fail_on_skip_enabled" "$gate_exit_code" \
      "$PASS_COUNT" "$SKIP_COUNT" "$FAIL_COUNT" \
      "${CASE_RECORDS[@]+"${CASE_RECORDS[@]}"}" >"$tmp_out" <<'PY'
import datetime, hashlib, json, os, sys
fail_on_skip = bool(int(sys.argv[1])); gate_exit_code = int(sys.argv[2])
pass_count, skip_count, fail_count = (int(sys.argv[i]) for i in (3, 4, 5))
cases = []
for entry in sys.argv[6:]:
    name, target_var, tamper_mode, status, detail = entry.split("|", 4)
    cases.append({"case": name, "target_env_var": target_var,
                  "tamper_mode": tamper_mode, "status": status,
                  "detail": detail})
passed = (fail_count == 0) and not (fail_on_skip and skip_count > 0)
canonical = json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()
payload = {
    "schema": "witness-zero.script-tamper-matrix.v1",
    "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "gate_script": os.environ.get("GATE_SCRIPT_PATH", ""),
    "gate_script_sha256": os.environ.get("GATE_SCRIPT_SHA256", ""),
    "fail_on_skip": fail_on_skip,
    "exit_code": gate_exit_code,
    "status": "PASS" if passed else "FAIL",
    "counts": {"total": len(cases), "pass": pass_count,
               "skip": skip_count, "fail": fail_count},
    "cases_canonical_sha256": hashlib.sha256(canonical).hexdigest(),
    "cases": cases,
}
json.dump(payload, sys.stdout, indent=2, sort_keys=True)
sys.stdout.write("\n")
PY
  then
    rm -f "$tmp_out"
    return 1
  fi
  chmod 0640 "$tmp_out"
  mv -f "$tmp_out" "$out_path"
  digest="$(sha256_file_hex "$out_path")" || return 1
  target_label="$(basename "$out_path")"
  tmp_sha="$(mktemp "${sha_parent}/.wz_tamper_sha.XXXXXX")"
  printf '%s  %s\n' "$digest" "$target_label" >"$tmp_sha"
  chmod 0640 "$tmp_sha"
  mv -f "$tmp_sha" "$sha_path"
}

verify_attestation_sidecar() {
  local out_path="$1" sha_path="$2"
  local expected_label recorded_digest actual_digest recorded_label line_count
  [[ -n "$out_path" ]] || return 0
  [[ -z "$sha_path" ]] && sha_path="${out_path}.sha256"
  assert_pre_gate_file_hygiene "$out_path" || return 1
  assert_pre_gate_file_hygiene "$sha_path" || return 1
  line_count="$(wc -l <"$sha_path" | tr -d '[:space:]')"
  if [[ "$line_count" != "1" ]]; then
    printf 'Attestation verification failed: expected 1 line in %s, got %s\n' \
      "$sha_path" "$line_count" >&2
    return 1
  fi
  recorded_digest="$(awk 'NR == 1 {print tolower($1)}' "$sha_path")"
  recorded_label="$(awk 'NR == 1 {print $2}' "$sha_path")"
  expected_label="$(basename "$out_path")"
  if ! [[ "$recorded_digest" =~ ^[0-9a-f]{64}$ ]]; then
    printf 'Attestation verification failed: malformed digest in %s\n' "$sha_path" >&2
    return 1
  fi
  if [[ "$recorded_label" != "$expected_label" ]]; then
    printf 'Attestation verification failed: sidecar label mismatch (%s != %s)\n' \
      "$recorded_label" "$expected_label" >&2
    return 1
  fi
  actual_digest="$(sha256_file_hex "$out_path")" || return 1
  if [[ "$actual_digest" != "$recorded_digest" ]]; then
    printf 'Attestation verification failed: digest mismatch\n' >&2
    return 1
  fi
  # Semantic verification: hashes alone do not make a PASS true.
  GATE_SCRIPT_SHA256="$(sha256_file_hex "${BASH_SOURCE[0]}")" \
  python3 - "$out_path" <<'PY'
import hashlib, json, os, sys
with open(sys.argv[1], "rb") as fh:
    doc = json.load(fh)
def fail(msg):
    raise SystemExit(f"Attestation verification failed: {msg}")
if doc.get("schema") != "witness-zero.script-tamper-matrix.v1":
    fail("schema mismatch")
cases = doc.get("cases")
if not isinstance(cases, list):
    fail("cases is not a list")
canonical = json.dumps(cases, sort_keys=True, separators=(",", ":")).encode()
if doc.get("cases_canonical_sha256") != hashlib.sha256(canonical).hexdigest():
    fail("cases_canonical_sha256 mismatch")
counts = {"PASS": 0, "SKIP": 0, "FAIL": 0}
for case in cases:
    if set(case) != {"case", "target_env_var", "tamper_mode", "status", "detail"}:
        fail(f"case record keys wrong: {sorted(case)}")
    if case["status"] not in counts:
        fail(f"unknown case status {case['status']!r}")
    counts[case["status"]] += 1
expected_counts = {"total": len(cases), "pass": counts["PASS"],
                   "skip": counts["SKIP"], "fail": counts["FAIL"]}
if doc.get("counts") != expected_counts:
    fail(f"counts {doc.get('counts')} != recomputed {expected_counts}")
fail_on_skip = doc.get("fail_on_skip")
if not isinstance(fail_on_skip, bool):
    fail("fail_on_skip is not a bool")
passed = counts["FAIL"] == 0 and not (fail_on_skip and counts["SKIP"] > 0)
if doc.get("status") != ("PASS" if passed else "FAIL"):
    fail("status inconsistent with cases")
if doc.get("exit_code") != (0 if passed else 1):
    fail("exit_code inconsistent with status")
if doc.get("gate_script_sha256") != os.environ.get("GATE_SCRIPT_SHA256"):
    fail("gate_script_sha256 does not match this gate script")
PY
}

sign_attestation_sidecar() {
  # $1 sidecar, $2 signature output, $3 signer command (argv words, no
  # shell evaluation; invoked as: cmd... <sidecar> <tmp-sig-output>).
  local sidecar="$1" sig_path="$2" sign_cmd="$3"
  local trimmed parent_dir tmp_sig
  local -a argv=()
  trimmed="$(printf '%s' "$sign_cmd" | tr -d '[:space:]')"
  if [[ -z "$trimmed" ]]; then
    printf 'Signing failed: empty/whitespace SIGN_CMD\n' >&2
    return 1
  fi
  read -ra argv <<<"$sign_cmd"
  assert_pre_gate_file_hygiene "$sidecar" || return 1
  if [[ -L "$sig_path" ]]; then
    printf 'Signing failed: signature path is a symlink: %s\n' "$sig_path" >&2
    return 1
  fi
  parent_dir="$(dirname "$sig_path")"
  if [[ -L "$parent_dir" || ! -d "$parent_dir" ]]; then
    printf 'Signing failed: invalid signature parent directory\n' >&2
    return 1
  fi
  tmp_sig="$(mktemp "${parent_dir}/.wz_sig.XXXXXX")"
  if ! "${argv[@]}" "$sidecar" "$tmp_sig"; then
    rm -f "$tmp_sig"
    printf 'Signing failed: signer command exited non-zero; no signature published\n' >&2
    return 1
  fi
  if [[ -L "$tmp_sig" || ! -f "$tmp_sig" || ! -s "$tmp_sig" ]]; then
    rm -f "$tmp_sig"
    printf 'Signing failed: signer produced no signature\n' >&2
    return 1
  fi
  chmod 0640 "$tmp_sig"
  mv -f "$tmp_sig" "$sig_path"
}

run_attestation_self_check() {
  local probe_dir probe_json probe_sha probe_decoy probe_sig probe_fail_signer
  local saved_records saved_pass saved_skip saved_fail
  probe_dir="$(mktemp -d)"
  probe_json="${probe_dir}/summary.json"
  probe_sha="${probe_dir}/summary.json.sha256"
  probe_decoy="${probe_dir}/decoy.sha256"
  probe_sig="${probe_dir}/summary.json.sha256.sig"
  probe_fail_signer="${probe_dir}/fail_signer.sh"
  saved_records=("${CASE_RECORDS[@]+"${CASE_RECORDS[@]}"}")
  saved_pass="$PASS_COUNT"; saved_skip="$SKIP_COUNT"; saved_fail="$FAIL_COUNT"
  restore_state() {
    CASE_RECORDS=("${saved_records[@]+"${saved_records[@]}"}")
    PASS_COUNT="$saved_pass"; SKIP_COUNT="$saved_skip"; FAIL_COUNT="$saved_fail"
    rm -rf "$probe_dir"
  }
  CASE_RECORDS=("self_check|NONE|none|PASS|synthetic")
  PASS_COUNT=1; SKIP_COUNT=0; FAIL_COUNT=0
  if ! write_attestation_summary "$probe_json" "$probe_sha" 0 0; then
    restore_state; return 1
  fi
  if ! verify_attestation_sidecar "$probe_json" "$probe_sha"; then
    restore_state; return 1
  fi
  # 1. Symlinked sidecar must fail closed.
  printf '0000000000000000000000000000000000000000000000000000000000000000  summary.json\n' >"$probe_decoy"
  chmod 0640 "$probe_decoy"
  rm -f "$probe_sha"
  ln -s "$probe_decoy" "$probe_sha"
  if verify_attestation_sidecar "$probe_json" "$probe_sha" >/dev/null 2>&1; then
    printf 'Attestation self-check failed: symlinked sidecar not rejected\n' >&2
    restore_state; return 1
  fi
  # 2. Mutated JSON payload must fail digest verification.
  rm -f "$probe_sha"
  write_attestation_summary "$probe_json" "$probe_sha" 0 0 || { restore_state; return 1; }
  chmod 0640 "$probe_json"
  printf '\n' >>"$probe_json"
  if verify_attestation_sidecar "$probe_json" "$probe_sha" >/dev/null 2>&1; then
    printf 'Attestation self-check failed: mutated JSON not rejected\n' >&2
    restore_state; return 1
  fi
  # 3. Forged PASS over a FAIL case, hashes recomputed, must fail semantics.
  CASE_RECORDS=("self_check|NONE|none|FAIL|synthetic")
  PASS_COUNT=0; SKIP_COUNT=0; FAIL_COUNT=1
  rm -f "$probe_json" "$probe_sha"
  write_attestation_summary "$probe_json" "$probe_sha" 0 1 || { restore_state; return 1; }
  python3 - "$probe_json" <<'PY'
import json, sys
path = sys.argv[1]
doc = json.load(open(path))
doc["status"] = "PASS"; doc["exit_code"] = 0
json.dump(doc, open(path, "w"), indent=2, sort_keys=True)
PY
  chmod 0640 "$probe_json"
  printf '%s  summary.json\n' "$(sha256_file_hex "$probe_json")" >"$probe_sha"
  chmod 0640 "$probe_sha"
  if verify_attestation_sidecar "$probe_json" "$probe_sha" >/dev/null 2>&1; then
    printf 'Attestation self-check failed: forged PASS not rejected\n' >&2
    restore_state; return 1
  fi
  # Regenerate clean summary + sidecar before signing probes.
  CASE_RECORDS=("self_check|NONE|none|PASS|synthetic")
  PASS_COUNT=1; SKIP_COUNT=0; FAIL_COUNT=0
  rm -f "$probe_json" "$probe_sha" "$probe_sig"
  write_attestation_summary "$probe_json" "$probe_sha" 0 0 || { restore_state; return 1; }
  # 4. Failing signer must be rejected and publish nothing.
  cat >"$probe_fail_signer" <<'EOF'
#!/usr/bin/env bash
printf 'partial-sig\n' >"$2"
exit 1
EOF
  chmod 0700 "$probe_fail_signer"
  if sign_attestation_sidecar "$probe_sha" "$probe_sig" "$probe_fail_signer" >/dev/null 2>&1; then
    printf 'Attestation self-check failed: failing signer not rejected\n' >&2
    restore_state; return 1
  fi
  if [[ -e "$probe_sig" ]]; then
    printf 'Attestation self-check failed: failed signer left a signature\n' >&2
    restore_state; return 1
  fi
  # 5. Whitespace-only signer command must be rejected.
  if sign_attestation_sidecar "$probe_sha" "$probe_sig" "   " >/dev/null 2>&1; then
    printf 'Attestation self-check failed: whitespace SIGN_CMD not rejected\n' >&2
    restore_state; return 1
  fi
  restore_state
  echo "Attestation self-check passed (digest + canonical hash + semantics + symlink/drift + signer probes)."
}

# Build a minimal fixture repo whose clean gate passes, then tamper one
# script. Manifest + RO snapshot are generated from the clean fixture,
# so content tampering is also caught by the manifest -- but hygiene
# must reject first, before execution (sentinel proves it).
make_fixture_repo() {
  local repo_dir="$1"
  local build_dir="${repo_dir}/build" scripts_dir="${repo_dir}/scripts"
  local tests_dir="${repo_dir}/tests" workflows_dir="${repo_dir}/.github/workflows"
  mkdir -p "$build_dir" "$scripts_dir" "$tests_dir" "$workflows_dir"
  chmod 0750 "$repo_dir" "$build_dir" "$scripts_dir" "$tests_dir" "$workflows_dir"
  printf 'print("ok")\n' >"${build_dir}/witness-zero.pyz"
  printf '%s  build/witness-zero.pyz\n' \
    "$(sha256_file_hex "${build_dir}/witness-zero.pyz")" \
    >"${build_dir}/witness-zero.pyz.sha256"
  printf 'VALUE = 1\n' >"${repo_dir}/module.py"
  cat >"${workflows_dir}/ci.yml" <<'EOF'
jobs:
  gate:
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
EOF
  local f
  for f in "${scripts_dir}/audit_workflow_sha_pins.sh" \
           "${tests_dir}/smoke_workflow_sha_audit.sh" \
           "${tests_dir}/smoke_witness_zero.sh"; do
    printf '#!/usr/bin/env bash\nexit 0\n' >"$f"
  done
  chmod 0640 "${build_dir}/witness-zero.pyz" \
    "${build_dir}/witness-zero.pyz.sha256" "${repo_dir}/module.py" \
    "${scripts_dir}/audit_workflow_sha_pins.sh" \
    "${tests_dir}/smoke_workflow_sha_audit.sh" \
    "${tests_dir}/smoke_witness_zero.sh"
  : >"${repo_dir}/wz_modules.sha256"
  local rel
  for rel in module.py scripts/audit_workflow_sha_pins.sh \
             tests/smoke_workflow_sha_audit.sh tests/smoke_witness_zero.sh; do
    printf '%s  %s\n' "$(sha256_file_hex "${repo_dir}/${rel}")" "$rel" \
      >>"${repo_dir}/wz_modules.sha256"
  done
  chmod 0640 "${repo_dir}/wz_modules.sha256"
  cp "${repo_dir}/wz_modules.sha256" "${build_dir}/wz_modules.sha256.ro"
  chmod 0640 "${build_dir}/wz_modules.sha256.ro"
}

run_fixture_gate() {
  local repo_dir="$1" log_file="$2"
  REPO_ROOT="$repo_dir" \
  BUILD_DIR="${repo_dir}/build" \
  PYZ_PATH="${repo_dir}/build/witness-zero.pyz" \
  PYZ_SHA_PATH="${repo_dir}/build/witness-zero.pyz.sha256" \
  MODULES_SHA_PATH="${repo_dir}/wz_modules.sha256" \
  RO_SHA_PATH="${repo_dir}/build/wz_modules.sha256.ro" \
  WORKFLOW_AUDIT_SCRIPT="${repo_dir}/scripts/audit_workflow_sha_pins.sh" \
  WORKFLOW_AUDIT_TESTS="${repo_dir}/tests/smoke_workflow_sha_audit.sh" \
  SMOKE_TEST_SCRIPT="${repo_dir}/tests/smoke_witness_zero.sh" \
    bash "${BASH_SOURCE[0]}" gate >"$log_file" 2>&1
}

assert_gate_rejects_script_tamper() {
  local case_name="$1" target_var="$2" target_rel_path="$3" tamper_mode="$4"
  local tmp_root repo_dir outside_dir sentinel log_file rc target_abs outside_target expected_msg
  tmp_root="$(mktemp -d)"
  repo_dir="${tmp_root}/repo"
  outside_dir="${tmp_root}/outside"
  mkdir -p "$outside_dir"
  chmod 0750 "$outside_dir"
  make_fixture_repo "$repo_dir"
  sentinel="${tmp_root}/executed.sentinel"
  target_abs="${repo_dir}/${target_rel_path}"
  outside_target="${outside_dir}/$(basename "$target_abs").outside"
  case "$tamper_mode" in
    hardlink)
      printf '#!/usr/bin/env bash\necho "executed" >"%s"\nexit 0\n' "$sentinel" >"$target_abs"
      chmod 0640 "$target_abs"
      ln "$target_abs" "$outside_target"
      expected_msg="expected nlink == 1 for ${target_abs}, got '2'"
      ;;
    symlink)
      printf '#!/usr/bin/env bash\necho "executed" >"%s"\nexit 0\n' "$sentinel" >"$outside_target"
      chmod 0640 "$outside_target"
      rm -f "$target_abs"
      ln -s "$outside_target" "$target_abs"
      expected_msg="required file must not be a symlink: ${target_abs}"
      ;;
    dangling)
      rm -f "$target_abs"
      ln -s "${outside_target}.missing" "$target_abs"
      expected_msg="required file must not be a symlink: ${target_abs}"
      ;;
    mode_0664)
      printf '#!/usr/bin/env bash\necho "executed" >"%s"\nexit 0\n' "$sentinel" >"$target_abs"
      chmod 0664 "$target_abs"
      expected_msg="has group/world write bits set (0664)"
      ;;
    mode_4640|mode_2640|mode_1640)
      printf '#!/usr/bin/env bash\necho "executed" >"%s"\nexit 0\n' "$sentinel" >"$target_abs"
      chmod 0640 "$target_abs"
      expected_msg="has unexpected special mode bits (${tamper_mode#mode_})"
      local oct="${tamper_mode#mode_}"
      chmod "$oct" "$target_abs" || true
      if ! assert_special_mode_persisted "$target_abs" "$oct"; then
        record_skip "$case_name" "$target_var" "$tamper_mode" \
          "filesystem stripped or rejected ${oct} special mode"
        rm -rf "$tmp_root"
        return 0
      fi
      ;;
    *)
      record_fail "$case_name" "$target_var" "$tamper_mode" \
        "unknown tamper_mode '${tamper_mode}'"
      rm -rf "$tmp_root"
      return 0
      ;;
  esac
  log_file="${tmp_root}/gate.log"
  set +e
  run_fixture_gate "$repo_dir" "$log_file"
  rc=$?
  set -e
  if (( rc == 0 )); then
    record_fail "$case_name" "$target_var" "$tamper_mode" \
      "expected gate to fail, exited 0"
  elif ! grep -Fq "$expected_msg" "$log_file"; then
    record_fail "$case_name" "$target_var" "$tamper_mode" \
      "missing expected diagnostic '${expected_msg}'"
    cat "$log_file" >&2
  elif [[ -e "$sentinel" ]]; then
    record_fail "$case_name" "$target_var" "$tamper_mode" \
      "tampered ${target_var} executed before rejection"
  else
    record_pass "$case_name" "$target_var" "$tamper_mode"
  fi
  rm -rf "$tmp_root"
}

run_tamper_matrix() {
  local fail_on_skip_enabled=0 flag_rc=0 final_exit=0
  if parse_bool_flag "$FAIL_ON_SKIP"; then
    fail_on_skip_enabled=1
  else
    flag_rc=$?
    (( flag_rc == 2 )) && return 2
  fi
  local targets=(
    "smoke_test_script|SMOKE_TEST_SCRIPT|tests/smoke_witness_zero.sh"
    "workflow_audit_script|WORKFLOW_AUDIT_SCRIPT|scripts/audit_workflow_sha_pins.sh"
    "workflow_audit_tests|WORKFLOW_AUDIT_TESTS|tests/smoke_workflow_sha_audit.sh"
  )
  local modes=("hardlink" "symlink" "dangling" "mode_0664" "mode_4640" "mode_2640" "mode_1640")
  local entry slug var_name rel_path mode
  for entry in "${targets[@]}"; do
    IFS='|' read -r slug var_name rel_path <<<"$entry"
    for mode in "${modes[@]}"; do
      assert_gate_rejects_script_tamper \
        "reject_${mode}_${slug}" "$var_name" "$rel_path" "$mode"
    done
  done
  printf 'Script tamper matrix summary: PASS=%d SKIP=%d FAIL=%d (FAIL_ON_SKIP=%d)\n' \
    "$PASS_COUNT" "$SKIP_COUNT" "$FAIL_COUNT" "$fail_on_skip_enabled"
  if (( SKIP_COUNT > 0 )); then
    printf 'Capability skips (%d):\n' "$SKIP_COUNT"
    local item
    for item in "${SKIPPED_CASES[@]}"; do printf '  - %s\n' "$item"; done
  fi
  if (( FAIL_COUNT > 0 )); then
    final_exit=1
  elif (( fail_on_skip_enabled == 1 && SKIP_COUNT > 0 )); then
    printf 'Failing closed: FAIL_ON_SKIP=1 and %d special-mode case(s) were skipped.\n' \
      "$SKIP_COUNT" >&2
    final_exit=1
  fi
  # Self-check BEFORE any summary is published.
  run_attestation_self_check || return 1
  if [[ -n "$SUMMARY_JSON_PATH" ]]; then
    write_attestation_summary "$SUMMARY_JSON_PATH" "$SUMMARY_SHA256_PATH" \
      "$fail_on_skip_enabled" "$final_exit" || return 1
    verify_attestation_sidecar "$SUMMARY_JSON_PATH" "$SUMMARY_SHA256_PATH" || return 1
    if [[ -n "$SIGN_CMD" ]]; then
      local sha_path="${SUMMARY_SHA256_PATH:-${SUMMARY_JSON_PATH}.sha256}"
      sign_attestation_sidecar "$sha_path" "${sha_path}.sig" "$SIGN_CMD" || return 1
    fi
  fi
  return "$final_exit"
}

run_ro_mismatch_smoke() {
  local tmp_root repo_dir log_file rc
  tmp_root="$(mktemp -d)"
  repo_dir="${tmp_root}/repo"
  make_fixture_repo "$repo_dir"
  printf 'cafebabe  module.py\n' >"${repo_dir}/build/wz_modules.sha256.ro"
  chmod 0640 "${repo_dir}/build/wz_modules.sha256.ro"
  log_file="${tmp_root}/ro_mismatch.log"
  set +e
  run_fixture_gate "$repo_dir" "$log_file"
  rc=$?
  set -e
  # Check the log BEFORE deleting the fixture (original bug: rm first).
  if (( rc == 0 )); then
    printf 'RO mismatch smoke failed: gate exited 0\n' >&2
    rm -rf "$tmp_root"
    return 1
  fi
  if ! grep -Fq "RO snapshot digest mismatch" "$log_file"; then
    printf 'RO mismatch smoke failed: missing diagnostic\n' >&2
    cat "$log_file" >&2
    rm -rf "$tmp_root"
    return 1
  fi
  rm -rf "$tmp_root"
  echo "PASS [ro_snapshot_digest_mismatch]"
}

run_ci_release_gate() {
  local tmp_log required
  tmp_log="$(mktemp)"
  for required in \
    "$PYZ_PATH" "$PYZ_SHA_PATH" "$MODULES_SHA_PATH" "$RO_SHA_PATH" \
    "$WORKFLOW_AUDIT_SCRIPT" "$WORKFLOW_AUDIT_TESTS" "$SMOKE_TEST_SCRIPT"
  do
    # Hygiene first: a symlink must be named as a symlink, not as an
    # escape (realpath would resolve it outside the repo).
    if ! assert_pre_gate_file_hygiene "$required" || \
       ! assert_under_repo_root "$required"; then
      rm -f "$tmp_log"
      return 1
    fi
  done
  # RO snapshot is required: deleting it must not bypass the manifest.
  if ! assert_ro_snapshot_matches_manifest; then
    rm -f "$tmp_log"; return 1
  fi
  if ! REPO_ROOT="$REPO_ROOT" \
       WORKFLOW_DIR="${REPO_ROOT}/.github/workflows" \
       bash "$WORKFLOW_AUDIT_SCRIPT" >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  if ! verify_checksum_file "$PYZ_SHA_PATH" "$REPO_ROOT" >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  if ! verify_checksum_file "$MODULES_SHA_PATH" "$REPO_ROOT" >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  if ! python3 "$PYZ_PATH" self-test >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  if ! REPO_ROOT="$REPO_ROOT" AUDIT_SCRIPT="$WORKFLOW_AUDIT_SCRIPT" \
       bash "$WORKFLOW_AUDIT_TESTS" >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  if ! REPO_ROOT="$REPO_ROOT" bash "$SMOKE_TEST_SCRIPT" >"$tmp_log" 2>&1; then
    cat "$tmp_log" >&2; rm -f "$tmp_log"; return 1
  fi
  rm -f "$tmp_log"
  echo "CI gate passed."
}

case "$MODE" in
  gate) run_ci_release_gate ;;
  tamper-matrix) run_tamper_matrix ;;
  ro-mismatch-smoke) run_ro_mismatch_smoke ;;
  all)
    run_ci_release_gate
    run_tamper_matrix
    run_ro_mismatch_smoke
    ;;
  *)
    printf 'Usage: %s [gate|tamper-matrix|ro-mismatch-smoke|all]\n' "$0" >&2
    exit 2
    ;;
esac
