#!/bin/sh
# POSIX bootstrap: no Python runtime is needed until a signed bundle is verified.
set -eu
BASE=${LAB_MONITOR_BASE_URL:-https://lab.cai-server.site}
KEY=${LAB_MONITOR_TRUSTED_KEY_FILE:-}
case "$(uname -s):$(uname -m)" in
  Linux:x86_64|Linux:amd64) PLATFORM=linux; SUFFIX=linux-x64 ;;
  Darwin:x86_64|Darwin:arm64) echo 'macOS artifacts are not release-ready; refusing installation.' >&2; exit 2 ;;
  *) echo 'Unsupported operating system or CPU architecture.' >&2; exit 2 ;;
esac
command -v curl >/dev/null 2>&1 || { echo 'curl is required' >&2; exit 2; }
command -v openssl >/dev/null 2>&1 || { echo 'OpenSSL is required' >&2; exit 2; }
openssl version | grep '^OpenSSL 3\.' >/dev/null 2>&1 || { echo 'A trusted OpenSSL 3 installation with Ed25519 support is required for bootstrap verification.' >&2; exit 2; }
TMP=$(mktemp -d "${TMPDIR:-/tmp}/lab-monitor-bootstrap.XXXXXXXX")
trap 'rm -rf "$TMP"' EXIT HUP INT TERM
if [ -z "$KEY" ]; then
  cat > "$TMP/trusted-public.pem" <<'PINNED_KEY'
__TRUSTED_RELEASE_PUBLIC_KEY__
PINNED_KEY
  KEY="$TMP/trusted-public.pem"
fi
if ! openssl pkey -pubin -in "$KEY" -noout >/dev/null 2>&1; then
  echo 'Trusted release public key is not provisioned; refusing installation.' >&2; exit 3
fi
fetch() { curl -fsSL --connect-timeout 5 --max-time 60 "$1" -o "$2"; }
verify() { openssl pkeyutl -verify -rawin -pubin -inkey "$KEY" -in "$1" -sigfile "$2" >/dev/null 2>&1 || { echo 'Release signature invalid.' >&2; exit 3; }; }
fetch "$BASE/releases/stable.json" "$TMP/stable.json"
fetch "$BASE/releases/stable.json.sig" "$TMP/stable.json.sig"
verify "$TMP/stable.json" "$TMP/stable.json.sig"
VERSION=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([0-9][0-9.]*\)".*/\1/p' "$TMP/stable.json")
MANIFEST_URL=$(sed -n 's/.*"manifest_url"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$TMP/stable.json")
SIGNATURE_URL=$(sed -n 's/.*"manifest_signature_url"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$TMP/stable.json")
case "$VERSION" in ''|*[!0-9.]* ) echo 'Malformed stable manifest version.' >&2; exit 3 ;; esac
case "$MANIFEST_URL:$SIGNATURE_URL" in "$BASE/releases/$VERSION/manifest.json:$BASE/releases/$VERSION/release-signature") ;; *) echo 'Stable manifest points outside its immutable release directory.' >&2; exit 3 ;; esac
fetch "$MANIFEST_URL" "$TMP/manifest.json"
fetch "$SIGNATURE_URL" "$TMP/release-signature"
verify "$TMP/manifest.json" "$TMP/release-signature"
grep -Eq '"schema_version"[[:space:]]*:[[:space:]]*1' "$TMP/manifest.json" || { echo 'Unsupported signed manifest schema.' >&2; exit 3; }
grep -Eq '"version"[[:space:]]*:[[:space:]]*"'"$VERSION"'"' "$TMP/manifest.json" || { echo 'Stable and release manifest versions differ.' >&2; exit 3; }
ARTIFACT_NAME="lab-monitor-$VERSION-linux-x64.tar.gz"
ARTIFACT_URL="$BASE/releases/$VERSION/$ARTIFACT_NAME"
ARTIFACT_LINE=$(grep -F "$ARTIFACT_NAME" "$TMP/manifest.json" | grep -F '"os"' | grep -F '"architecture"' || true)
printf '%s\n' "$ARTIFACT_LINE" | grep -q 'linux' && printf '%s\n' "$ARTIFACT_LINE" | grep -q 'x86_64' || { echo 'Signed artifact platform does not match this computer.' >&2; exit 3; }
ARTIFACT_SHA=$(printf '%s\n' "$ARTIFACT_LINE" | sed -n 's/.*"sha256"[[:space:]]*:[[:space:]]*"\([a-f0-9]\{64\}\)".*/\1/p')
ARTIFACT_SIZE=$(printf '%s\n' "$ARTIFACT_LINE" | sed -n 's/.*"size"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p')
[ -n "$ARTIFACT_SHA" ] && [ -n "$ARTIFACT_SIZE" ] || { echo 'Signed manifest has no matching Linux x64 artifact.' >&2; exit 3; }
fetch "$ARTIFACT_URL" "$TMP/$ARTIFACT_NAME"
ACTUAL_SIZE=$(wc -c < "$TMP/$ARTIFACT_NAME" | tr -d ' ')
ACTUAL_SHA=$(openssl dgst -sha256 "$TMP/$ARTIFACT_NAME" | sed 's/^.*= //')
[ "$ACTUAL_SIZE" = "$ARTIFACT_SIZE" ] && [ "$ACTUAL_SHA" = "$ARTIFACT_SHA" ] || { echo 'Release archive integrity failed.' >&2; exit 3; }
tar -tzf "$TMP/$ARTIFACT_NAME" | awk 'BEGIN{ok=1} /^\// || /(^|\/)\.\.($|\/)/ {ok=0} END{exit !ok}' || { echo 'Unsafe archive path.' >&2; exit 3; }
tar -tvzf "$TMP/$ARTIFACT_NAME" | awk 'BEGIN{ok=1} /^[lhcbp]/ {ok=0} END{exit !ok}' || { echo 'Archive contains unsupported links or special files.' >&2; exit 3; }
tar -xzf "$TMP/$ARTIFACT_NAME" -C "$TMP"
BUNDLE="$TMP/lab-monitor-$VERSION"
[ -f "$BUNDLE/install.sh" ] || { echo 'Verified archive lacks installer.' >&2; exit 3; }
if [ "${LAB_MONITOR_UNATTENDED:-0}" != 1 ]; then
  [ -r /dev/tty ] || { echo 'Interactive installation requires a controlling terminal.' >&2; exit 2; }
  </dev/tty
fi
sh "$BUNDLE/install.sh" "$BUNDLE"
