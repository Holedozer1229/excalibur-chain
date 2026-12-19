#!/usr/bin/env bash
# Failure-matrix smoke test for scripts/deploy_spark.sh.
# Builds a real git repo with an SSH-signed annotated tag and a fake
# kubectl; every tamper case must exit 1 with GATE_FAIL on stderr.
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DEPLOY="${REPO_ROOT}/scripts/deploy_spark.sh"
DIGEST="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
IMAGE="registry.example/spark@sha256:${DIGEST}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
REPO="${TMP}/repo"
BIN="${TMP}/bin"
mkdir -p "$REPO/deploy/spark" "$BIN"

cat >"${BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $*"
EOF
chmod 0755 "${BIN}/kubectl"

cd "$REPO"
git init -q
git config user.email "release@example.com"
git config user.name "Release"
ssh-keygen -q -t ed25519 -N "" -f "${TMP}/signing_key"
printf 'release@example.com %s\n' "$(cat "${TMP}/signing_key.pub")" \
  > allowed_signers
printf 'release@example.com\n' > allowlist.txt
cat > manifest.json <<EOF
{"brk": "BRK-04", "tail_spend_cap_usd": 0.0,
 "rent_extraction_allowed": false, "release_tag": "v1.0.0",
 "image": "${IMAGE}"}
EOF
cat > deploy/spark/spark-application.yaml <<'EOF'
apiVersion: sparkoperator.k8s.io/v1beta2
kind: SparkApplication
metadata:
  name: witness-zero-__RELEASE_TAG__
spec:
  image: __SPARK_IMAGE__
EOF
git add -A
git commit -qm "release"
git -c gpg.format=ssh -c user.signingkey="${TMP}/signing_key" \
  tag -s v1.0.0 -m "release v1.0.0"

run_deploy() {
  PATH="${BIN}:${PATH}" \
  RELEASE_TAG=v1.0.0 \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${REPO}/allowlist.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="$IMAGE" \
  DRY_RUN=1 \
    bash "$DEPLOY"
}

expect_pass() {
  local name="$1"; shift
  if ! "$@" >"${TMP}/out.log" 2>&1; then
    echo "FAIL deploy smoke [$name]: expected pass" >&2
    cat "${TMP}/out.log" >&2
    return 1
  fi
  echo "PASS deploy smoke [$name]"
}

expect_gate_fail() {
  local name="$1"; shift
  local rc=0
  "$@" >"${TMP}/out.log" 2>&1 || rc=$?
  if [[ $rc -ne 1 ]] || ! grep -q '^GATE_FAIL:' "${TMP}/out.log"; then
    echo "FAIL deploy smoke [$name]: expected exit 1 + GATE_FAIL, got rc=$rc" >&2
    cat "${TMP}/out.log" >&2
    return 1
  fi
  echo "PASS deploy smoke [$name]"
}

expect_pass "clean dry-run" run_deploy
expect_gate_fail "DRY_RUN=yes rejected" \
  env PATH="${BIN}:${PATH}" RELEASE_TAG=v1.0.0 DRY_RUN=yes \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${REPO}/allowlist.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="$IMAGE" bash "$DEPLOY"
expect_gate_fail "SKIP_TAG_VERIFY bypass rejected" \
  env PATH="${BIN}:${PATH}" RELEASE_TAG=v1.0.0 DRY_RUN=1 SKIP_TAG_VERIFY=1 \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${REPO}/allowlist.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="$IMAGE" bash "$DEPLOY"
expect_gate_fail "mutable image tag rejected" \
  env PATH="${BIN}:${PATH}" RELEASE_TAG=v1.0.0 DRY_RUN=1 \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${REPO}/allowlist.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="registry.example/spark:latest" bash "$DEPLOY"
expect_gate_fail "image/manifest mismatch rejected" \
  env PATH="${BIN}:${PATH}" RELEASE_TAG=v1.0.0 DRY_RUN=1 \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${REPO}/allowlist.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="registry.example/spark@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" \
  bash "$DEPLOY"

# Manifest invariant tampering (working tree becomes dirty too; the
# manifest check runs first, so GATE_FAIL either way is the contract).
cp manifest.json "${TMP}/manifest.bak"
sed -i 's/"tail_spend_cap_usd": 0.0/"tail_spend_cap_usd": 1.0/' manifest.json
expect_gate_fail "nonzero tail spend cap rejected" run_deploy
cp "${TMP}/manifest.bak" manifest.json
sed -i 's/"rent_extraction_allowed": false/"rent_extraction_allowed": true/' manifest.json
expect_gate_fail "rent extraction rejected" run_deploy
cp "${TMP}/manifest.bak" manifest.json

# Dirty tree with valid manifest.
echo dirty >> deploy/spark/spark-application.yaml
expect_gate_fail "dirty tree rejected" run_deploy
git checkout -q -- deploy/spark/spark-application.yaml

# Unapproved principal.
printf 'someone-else@example.com\n' > "${TMP}/allowlist-bad.txt"
expect_gate_fail "unapproved principal rejected" \
  env PATH="${BIN}:${PATH}" RELEASE_TAG=v1.0.0 DRY_RUN=1 \
  MANIFEST_PATH="${REPO}/manifest.json" \
  ALLOWED_SIGNERS_FILE="${REPO}/allowed_signers" \
  ALLOWLIST_FILE="${TMP}/allowlist-bad.txt" \
  SPARK_APP_TEMPLATE="${REPO}/deploy/spark/spark-application.yaml" \
  SPARK_IMAGE="$IMAGE" bash "$DEPLOY"

echo "Deploy Spark smoke tests passed."
