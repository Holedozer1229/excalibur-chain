#!/usr/bin/env bash
set -euo pipefail
umask 077

# Safe Harbor (BRK-04) Spark deployment primitive.
# Fail-closed: BRK-04 manifest invariants, annotated SSH-signed tag
# with allowlisted principal, clean tree at the tagged commit,
# manifest bound to tag + digest-pinned image. DRY_RUN defaults to 1
# and must be exactly 0 or 1. There is no SKIP_TAG_VERIFY bypass.

SPARK_MODE="${SPARK_MODE:-k8s}"                 # k8s | submit
RELEASE_TAG="${RELEASE_TAG:-}"
MANIFEST_PATH="${MANIFEST_PATH:-manifest.json}"
ALLOWED_SIGNERS_FILE="${ALLOWED_SIGNERS_FILE:-}"
ALLOWLIST_FILE="${ALLOWLIST_FILE:-}"
EXPECTED_NS="${EXPECTED_NS:-git}"
K8S_NAMESPACE="${K8S_NAMESPACE:-spark-jobs}"
SPARK_APP_TEMPLATE="${SPARK_APP_TEMPLATE:-deploy/spark/spark-application.yaml}"
SPARK_IMAGE="${SPARK_IMAGE:-}"
SPARK_MASTER="${SPARK_MASTER:-}"
SPARK_APP_JAR_OR_PY="${SPARK_APP_JAR_OR_PY:-}"
SPARK_MAIN_CLASS="${SPARK_MAIN_CLASS:-}"
DRY_RUN="${DRY_RUN:-1}"

fail() {
  echo "GATE_FAIL: $*" >&2
  exit 1
}

run_cmd() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

[[ "$DRY_RUN" == "0" || "$DRY_RUN" == "1" ]] \
  || fail "DRY_RUN must be exactly 0 or 1, got '${DRY_RUN}'"
if [[ -n "${SKIP_TAG_VERIFY:-}" && "${SKIP_TAG_VERIFY}" != "0" ]]; then
  fail "SKIP_TAG_VERIFY bypass is not supported"
fi
[[ "$RELEASE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] \
  || fail "RELEASE_TAG missing or contains unsafe characters"
[[ "$K8S_NAMESPACE" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] \
  || fail "K8S_NAMESPACE is not a valid namespace name"

# 1. BRK-04 invariants + binding fields in the release manifest.
[[ -f "$MANIFEST_PATH" && ! -L "$MANIFEST_PATH" ]] \
  || fail "manifest not found or is a symlink: $MANIFEST_PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is required"

MANIFEST_IMAGE="$(python3 - "$MANIFEST_PATH" "$RELEASE_TAG" <<'PY'
import json, sys
path, release_tag = sys.argv[1], sys.argv[2]
def no_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key {k!r}")
        obj[k] = v
    return obj
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f, object_pairs_hook=no_dupes)
except Exception as exc:
    sys.stderr.write(f"GATE_FAIL: invalid manifest JSON ({exc})\n")
    sys.exit(1)
if not isinstance(data, dict) or data.get("brk") != "BRK-04":
    sys.stderr.write("GATE_FAIL: manifest brk must be BRK-04\n"); sys.exit(1)
cap = data.get("tail_spend_cap_usd")
if type(cap) not in (int, float) or isinstance(cap, bool) or float(cap) != 0.0:
    sys.stderr.write("GATE_FAIL: tail_spend_cap_usd must equal 0.0\n"); sys.exit(1)
if data.get("rent_extraction_allowed") is not False:
    sys.stderr.write("GATE_FAIL: rent_extraction_allowed must be false\n"); sys.exit(1)
if data.get("release_tag") != release_tag:
    sys.stderr.write("GATE_FAIL: manifest release_tag does not match RELEASE_TAG\n")
    sys.exit(1)
image = data.get("image", "")
if not isinstance(image, str):
    sys.stderr.write("GATE_FAIL: manifest image must be a string\n"); sys.exit(1)
print(image)
PY
)" || exit 1

# 2. Annotated SSH-signed tag, allowlisted principal, clean tagged tree.
[[ -f "$ALLOWED_SIGNERS_FILE" && ! -L "$ALLOWED_SIGNERS_FILE" ]] \
  || fail "ALLOWED_SIGNERS_FILE not found or is a symlink"
[[ -f "$ALLOWLIST_FILE" && ! -L "$ALLOWLIST_FILE" ]] \
  || fail "ALLOWLIST_FILE not found or is a symlink"
command -v git >/dev/null 2>&1 || fail "git is required"
command -v ssh-keygen >/dev/null 2>&1 || fail "ssh-keygen is required"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 \
  || fail "not inside a git repository"
git cat-file -t "refs/tags/${RELEASE_TAG}" 2>/dev/null | grep -qx 'tag' \
  || fail "refs/tags/${RELEASE_TAG} is not an annotated tag object"
git -c gpg.format=ssh -c "gpg.ssh.allowedSignersFile=${ALLOWED_SIGNERS_FILE}" \
  verify-tag "refs/tags/${RELEASE_TAG}" >/dev/null 2>&1 \
  || fail "git verify-tag failed for refs/tags/${RELEASE_TAG}"

TAG_COMMIT="$(git rev-list -n 1 "refs/tags/${RELEASE_TAG}")"
HEAD_COMMIT="$(git rev-parse HEAD)"
[[ "$HEAD_COMMIT" == "$TAG_COMMIT" ]] \
  || fail "HEAD ${HEAD_COMMIT} is not the tagged commit ${TAG_COMMIT}"
[[ -z "$(git status --porcelain)" ]] \
  || fail "working tree is dirty; deploy only from a clean tagged tree"

WORK_DIR="$(mktemp -d)"
RENDERED=""
trap 'rm -rf "$WORK_DIR" ${RENDERED:+"$RENDERED"}' EXIT

git cat-file tag "refs/tags/${RELEASE_TAG}" > "$WORK_DIR/tag.obj"
# Signature is the LAST armor block in the tag object; a decoy block in
# the tag message must not be extracted instead.
python3 - "$WORK_DIR/tag.obj" "$WORK_DIR/tag.sig" <<'PY'
import sys
data = open(sys.argv[1], "rb").read()
begin = data.rfind(b"-----BEGIN SSH SIGNATURE-----")
end = data.rfind(b"-----END SSH SIGNATURE-----")
if begin < 0 or end < begin:
    sys.stderr.write("GATE_FAIL: missing SSH signature armor in tag\n")
    sys.exit(1)
end += len(b"-----END SSH SIGNATURE-----")
open(sys.argv[2], "wb").write(data[begin:end] + b"\n")
PY
[[ -s "$WORK_DIR/tag.sig" ]] || fail "missing SSH signature armor in tag"

mapfile -t FOUND_PRINCIPALS < <(
  ssh-keygen -Y find-principals \
    -f "$ALLOWED_SIGNERS_FILE" \
    -n "$EXPECTED_NS" \
    -s "$WORK_DIR/tag.sig" 2>/dev/null \
    | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
    | awk 'NF > 0' \
    | LC_ALL=C sort -u
)
[[ "${#FOUND_PRINCIPALS[@]}" -gt 0 ]] || fail "no SSH principals resolved for tag"
printf '%s\n' "${FOUND_PRINCIPALS[@]}" > "$WORK_DIR/found.txt"

sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$ALLOWLIST_FILE" \
  | awk 'NF > 0' \
  | LC_ALL=C sort -u > "$WORK_DIR/allow.txt"
[[ -s "$WORK_DIR/allow.txt" ]] || fail "allowlist has no valid principals"

UNAPPROVED="$(LC_ALL=C comm -23 "$WORK_DIR/found.txt" "$WORK_DIR/allow.txt")"
[[ -z "$UNAPPROVED" ]] || fail "unapproved signer principal(s): ${UNAPPROVED//$'\n'/, }"

# 3. Deploy.
case "$SPARK_MODE" in
  k8s)
    command -v kubectl >/dev/null 2>&1 || fail "kubectl is required for SPARK_MODE=k8s"
    [[ -f "$SPARK_APP_TEMPLATE" && ! -L "$SPARK_APP_TEMPLATE" ]] \
      || fail "SparkApplication manifest missing or symlink: $SPARK_APP_TEMPLATE"
    [[ "$SPARK_IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]*@sha256:[0-9a-f]{64}$ ]] \
      || fail "SPARK_IMAGE must be digest-pinned (@sha256:<64 hex>)"
    [[ "$MANIFEST_IMAGE" == "$SPARK_IMAGE" ]] \
      || fail "SPARK_IMAGE does not match manifest image"
    grep -q '__SPARK_IMAGE__' "$SPARK_APP_TEMPLATE" \
      || fail "template lacks __SPARK_IMAGE__ placeholder"
    grep -q '__RELEASE_TAG__' "$SPARK_APP_TEMPLATE" \
      || fail "template lacks __RELEASE_TAG__ placeholder"
    RENDERED="$(mktemp)"
    sed \
      -e "s|__SPARK_IMAGE__|${SPARK_IMAGE}|g" \
      -e "s|__RELEASE_TAG__|${RELEASE_TAG}|g" \
      "$SPARK_APP_TEMPLATE" > "$RENDERED"
    if grep -Eq '__[A-Z][A-Z0-9_]*__' "$RENDERED"; then
      fail "rendered manifest still contains placeholders"
    fi
    run_cmd kubectl apply -n "$K8S_NAMESPACE" -f "$RENDERED"
    ;;
  submit)
    command -v spark-submit >/dev/null 2>&1 \
      || fail "spark-submit is required for SPARK_MODE=submit"
    [[ -n "$SPARK_MASTER" ]] || fail "SPARK_MASTER is required for SPARK_MODE=submit"
    [[ -n "$SPARK_APP_JAR_OR_PY" && -f "$SPARK_APP_JAR_OR_PY" ]] \
      || fail "SPARK_APP_JAR_OR_PY is required and must exist"
    SUBMIT_ARGS=(
      --master "$SPARK_MASTER"
      --deploy-mode cluster
      --conf "spark.safeHarbor.brk=BRK-04"
      --conf "spark.safeHarbor.tailSpendCapUsd=0.0"
      --conf "spark.safeHarbor.rentExtractionAllowed=false"
      --conf "spark.safeHarbor.releaseTag=${RELEASE_TAG}"
    )
    if [[ -n "$SPARK_MAIN_CLASS" ]]; then
      [[ "$SPARK_APP_JAR_OR_PY" == *.jar ]] \
        || fail "SPARK_MAIN_CLASS is only valid for a jar"
      SUBMIT_ARGS+=(--class "$SPARK_MAIN_CLASS")
    fi
    SUBMIT_ARGS+=("$SPARK_APP_JAR_OR_PY")
    run_cmd spark-submit "${SUBMIT_ARGS[@]}"
    ;;
  *)
    fail "unsupported SPARK_MODE: $SPARK_MODE (expected k8s or submit)"
    ;;
esac

echo "DEPLOY_OK: mode=${SPARK_MODE} tag=${RELEASE_TAG} dry_run=${DRY_RUN}"
