#!/usr/bin/env bash
# Build witness-zero.pyz, regenerate the module manifest + RO snapshot.
# The gate verifies all three; editing any covered file without
# re-running this build fails the gate (by design).
set -euo pipefail
umask 077
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
mkdir -p build
python3 -m zipapp src -o build/witness-zero.pyz -p "/usr/bin/env python3"
chmod 0644 build/witness-zero.pyz
python3 - <<'PY'
import hashlib, pathlib
root = pathlib.Path(".")
covered = sorted(
    [p for p in root.glob("src/*.py")]
    + [p for p in root.glob("scripts/*.sh")]
    + [p for p in root.glob("tests/*.sh")]
    + [p for p in root.glob("tests/*.py")]
)
lines = []
for path in covered:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    lines.append(f"{digest}  {path.as_posix()}")
manifest = "\n".join(lines) + "\n"
pathlib.Path("wz_modules.sha256").write_text(manifest)
pathlib.Path("build/wz_modules.sha256.ro").write_text(manifest)
pyz = pathlib.Path("build/witness-zero.pyz")
digest = hashlib.sha256(pyz.read_bytes()).hexdigest()
pathlib.Path("build/witness-zero.pyz.sha256").write_text(
    f"{digest}  build/witness-zero.pyz\n")
print(f"built build/witness-zero.pyz, manifest covers {len(covered)} files")
PY
chmod 0644 wz_modules.sha256 build/wz_modules.sha256.ro \
  build/witness-zero.pyz.sha256
