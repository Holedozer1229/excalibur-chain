#!/bin/bash
# AetherionEXCAL macOS Installer Package
# Builds an unsigned architecture-specific .pkg for the combined wallet/node app.
# Intel x86_64 builds may run on compatible Hackintosh systems, but that is not
# an officially supported or certified platform.
#
# Usage:
#   bash build-macos-installer.sh  (on macOS)
#
# Requires PyInstaller and the macOS `productbuild`/`pkgbuild` tools from
# Xcode Command Line Tools. Signing and notarization are not performed.

set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

APP_NAME="AetherionEXCAL"
APP_VERSION="3.1.3"
OUTPUT_BASENAME="AetherionEXCAL-SkyNet-Full-${APP_VERSION}"
DIST_DIR="dist"
INSTALLER_DIR="installer"

echo "========================================"
echo "  ${APP_NAME} macOS Installer Builder"
echo "  Version ${APP_VERSION}"
echo "========================================"

# ─── Step 1: Check prerequisites ──────────────────────────────────────────

if [[ "$(uname)" != "Darwin" ]]; then
    echo "ERROR: This script must be run on macOS."
    exit 1
fi

if ! command -v productbuild &> /dev/null; then
    echo "ERROR: productbuild not found. Install Xcode Command Line Tools:"
    echo "  xcode-select --install"
    exit 1
fi

if ! command -v pkgbuild &> /dev/null; then
    echo "ERROR: pkgbuild not found. Install Xcode Command Line Tools."
    exit 1
fi

if ! command -v pyinstaller &> /dev/null; then
    echo "ERROR: PyInstaller is not installed in this macOS Python environment."
    exit 1
fi

MAC_ARCH="$(uname -m)"
if [[ "$MAC_ARCH" != "x86_64" && "$MAC_ARCH" != "arm64" ]]; then
    echo "ERROR: Unsupported macOS architecture: ${MAC_ARCH}"
    exit 1
fi

mkdir -p "$INSTALLER_DIR"
OUTPUT_PKG="${INSTALLER_DIR}/${OUTPUT_BASENAME}.pkg"
if [[ -e "$OUTPUT_PKG" ]]; then
    echo "ERROR: Refusing to overwrite existing installer: ${OUTPUT_PKG}"
    exit 1
fi

WORK_DIR="$(mktemp -d "${INSTALLER_DIR}/skynet-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT
APP_BUNDLE="${WORK_DIR}/${DIST_DIR}/${APP_NAME}.app"

# ─── Step 2: Build a fresh .app bundle in isolated staging ─────────────────

echo ""
echo "Building ${APP_NAME}.app for ${MAC_ARCH} with PyInstaller..."
pyinstaller --clean --windowed --name "${APP_NAME}" \
        --distpath "${WORK_DIR}/${DIST_DIR}" \
        --workpath "${WORK_DIR}/pyinstaller-build" \
        --specpath "$WORK_DIR" \
        --add-data "sphinx_os:sphinx_os" \
        --hidden-import=sphinx_os.nexus.quantum_spacetime \
        --hidden-import=sphinx_os.nexus.conscious_consensus \
        --hidden-import=sphinx_os.nexus.holographic_p2p \
        --hidden-import=sphinx_os.nexus.self_organizing_treasury \
        --hidden-import=sphinx_os.nexus.bonding_curve \
        --hidden-import=sphinx_os.nexus.zksync_bridge \
        --hidden-import=sphinx_os.nexus.btc_bridge \
        --hidden-import=sphinx_os.nexus.atomic_swap \
        --hidden-import=sphinx_os.nexus.knights_round_table \
        --hidden-import=sphinx_os.nexus.musig2 \
        --hidden-import=sphinx_os.nexus.frost \
        --hidden-import=sphinx_os.nexus.frostgate_python \
        --hidden-import=sphinx_os.nexus.ai_oracle_knight \
        --hidden-import=sphinx_os.nexus.knight_nft \
        --hidden-import=sphinx_os.nexus.orchestrator \
        --hidden-import=sphinx_os.nexus.erepr_protocol \
        --hidden-import=sphinx_os.nexus.opensql \
        --hidden-import=sphinx_os.nexus.genesis_vault \
        --hidden-import=skynet_beacon \
        --hidden-import=skynet_client \
        --hidden-import=p2p_layer \
        --hidden-import=fork_node \
        --hidden-import=genesis_fork \
        --hidden-import=secp256k1 \
        --hidden-import=txscript \
        --hidden-import=utxodb \
        --hidden-import=wallet_crypto \
        --hidden-import=cryptography \
        --hidden-import=prometheus_client \
        --hidden-import=numpy \
        --hidden-import=PIL \
        --hidden-import=PySide6.QtCharts \
        --hidden-import=desktop_shortcut \
        excal_wallet.py

if [[ ! -d "$APP_BUNDLE" ]]; then
    echo "ERROR: ${APP_NAME}.app not found in ${DIST_DIR}/"
    echo "Build it first with: pyinstaller AetherionEXCAL.spec"
    exit 1
fi

echo "✓ Found ${APP_NAME}.app"

# ─── Step 3: Build a component package and isolated installer resources ────

RESOURCES_DIR="${WORK_DIR}/resources"
mkdir -p "$RESOURCES_DIR"
cp "${PROJECT_DIR}/LICENSE" "${RESOURCES_DIR}/LICENSE"
if [[ -f "${PROJECT_DIR}/installer-bg.png" ]]; then
    cp "${PROJECT_DIR}/installer-bg.png" "$RESOURCES_DIR/installer-bg.png"
fi

COMPONENT_FILENAME="${OUTPUT_BASENAME}-component.pkg"
COMPONENT_PKG="${WORK_DIR}/${COMPONENT_FILENAME}"
pkgbuild \
    --component "$APP_BUNDLE" \
    --install-location /Applications \
    --identifier com.aetherion.excal.suite \
    --version "$APP_VERSION" \
    "$COMPONENT_PKG"

echo "✓ Built component package for ${MAC_ARCH}"

DISTRIBUTION="${WORK_DIR}/distribution.xml"
cat > "$DISTRIBUTION" << DIST_EOF
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="1">
    <title>AetherionEXCAL SkyNet Full ${APP_VERSION}</title>
    <background file="installer-bg.png" scaling="proportional"/>
    <background-darkAqua file="installer-bg.png" scaling="proportional"/>
    <domains enable_anywhere="false" enable_currentUserHome="false" enable_localSystem="true"/>
    <adminSettings allow-external-scripts="no"/>
    <welcome file="welcome.html"/>
    <license file="LICENSE"/>
    <options customize="never" require-scripts="false" hostArchitectures="${MAC_ARCH}"/>
    <choices-outline><line choice="default"/></choices-outline>
    <choice id="default"/>
    <pkg-ref id="com.aetherion.excal.suite"/>
</installer-gui-script>
<pkg-ref id="com.aetherion.excal.suite" version="${APP_VERSION}" onConclusion="none">${COMPONENT_FILENAME}</pkg-ref>
DIST_EOF

echo "✓ Created distribution.xml"

# ─── Step 4: Create welcome page ───────────────────────────────────────────

WELCOME="${RESOURCES_DIR}/welcome.html"
cat > "$WELCOME" << 'WELCOME_EOF'
<!DOCTYPE html>
<html>
<head>
    <style>
        body {
            background: #0a0a1a;
            color: #FFFFFF;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            height: 100vh;
            margin: 0;
            text-align: center;
        }
        h1 {
            color: #FFD700;
            font-size: 48px;
            margin-bottom: 10px;
            text-shadow: 0 0 20px rgba(255, 215, 0, 0.5);
        }
        h2 {
            color: #00E5FF;
            font-size: 24px;
            margin-bottom: 30px;
        }
        p {
            color: #B0B0D0;
            font-size: 16px;
            max-width: 500px;
            line-height: 1.6;
        }
        .features {
            margin-top: 30px;
            text-align: left;
        }
        .features li {
            color: #B0B0D0;
            margin: 8px 0;
            font-size: 14px;
        }
        .features li::marker {
            color: #FFD700;
        }
    </style>
</head>
<body>
    <h1>AETHERION</h1>
    <h2>AetherionEXCAL wallet and local node</h2>
    <p>This installer packages the EXCAL wallet interface and node software. It does not deploy software to other operators or guarantee a live peer connection.</p>
    <ul class="features">
        <li>P2P sync requires reachable peers or an operational SkyNet beacon.</li>
        <li>No peer seeds or production beacon endpoint are bundled as guaranteed services.</li>
        <li>Trifold/PQH is experimental and has not been independently certified as quantum-resistant.</li>
        <li>Review the included documentation before enabling network services.</li>
    </ul>
    <p style="margin-top: 30px; font-size: 12px; color: #6060A0;">
        www.aetherion-oracle.com
    </p>
</body>
</html>
WELCOME_EOF

echo "✓ Created welcome page"

# ─── Step 5: Build the .pkg installer ──────────────────────────────────────

productbuild \
    --distribution "$DISTRIBUTION" \
    --resources "$RESOURCES_DIR" \
    --package-path "$WORK_DIR" \
    "$OUTPUT_PKG"

if [[ ! -s "$OUTPUT_PKG" ]]; then
    echo "ERROR: Installer output is missing or empty: ${OUTPUT_PKG}"
    exit 1
fi

SIZE=$(du -h "$OUTPUT_PKG" | cut -f1)
echo ""
echo "========================================"
echo "  Installer built successfully"
echo "  ${OUTPUT_PKG} (${MAC_ARCH})"
echo "  Size: ${SIZE}"
echo "  Unsigned; signing and notarization were not performed."
echo "========================================"
echo "Install with: open ${OUTPUT_PKG}"
