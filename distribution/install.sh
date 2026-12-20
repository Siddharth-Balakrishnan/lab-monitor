#!/bin/sh
# POSIX bootstrap. Production deployment must pin its Ed25519 public key.
set -eu
BASE=${LAB_MONITOR_BASE_URL:-https://lab.cai-server.site}
KEY=${LAB_MONITOR_TRUSTED_KEY_FILE:-}
case "$(uname -s):$(uname -m)" in
  Linux:x86_64|Linux:amd64) PLATFORM=linux; SUFFIX=linux-x64 ;;
  Darwin:x86_64) PLATFORM=macos; SUFFIX=macos-intel ;;
  *) echo 'Unsupported operating system or CPU architecture.' >&2; exit 2 ;;
esac
command -v curl >/dev/null 2>&1 || { echo 'curl is required' >&2; exit 2; }
command -v openssl >/dev/null 2>&1 || { echo 'OpenSSL is required' >&2; exit 2; }
if [ "$PLATFORM" = macos ]; then
  openssl version | grep '^OpenSSL 3\.' >/dev/null 2>&1 || { echo 'Intel macOS bootstrap requires trusted OpenSSL 3 with Ed25519 support; Apple system LibreSSL is insufficient.' >&2; exit 2; }
fi
PYTHON=${LAB_MONITOR_PYTHON:-python3.12}
command -v "$PYTHON" >/dev/null 2>&1 || { echo 'Python 3.12 is required before installation.' >&2; exit 2; }
"$PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))' || { echo 'The bundle requires Python 3.12.' >&2; exit 2; }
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
MANIFEST_URL=$("$PYTHON" -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["schema_version"]==1; print(d["manifest_url"])' "$TMP/stable.json")
SIGNATURE_URL=$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifest_signature_url"])' "$TMP/stable.json")
fetch "$MANIFEST_URL" "$TMP/manifest.json"
fetch "$SIGNATURE_URL" "$TMP/release-signature"
verify "$TMP/manifest.json" "$TMP/release-signature"
"$PYTHON" - "$TMP/manifest.json" "$TMP/artifact-info" "$PLATFORM" "$SUFFIX" <<'PY'
import json, sys
from urllib.parse import urlparse
m=json.load(open(sys.argv[1]))
assert m.get('schema_version') == 1
matches=[a for a in m['artifacts'] if a['os']==sys.argv[3] and a['architecture']=='x86_64']
if len(matches)!=1:
 raise SystemExit('No approved release artifact for this platform')
item=matches[0]
assert item['name'].startswith('lab-monitor-') and item['name'].endswith('-'+sys.argv[4]+'.tar.gz')
parsed=urlparse(item['url'])
assert parsed.scheme=='https' or (parsed.scheme=='http' and parsed.hostname in ('127.0.0.1','localhost','::1'))
open(sys.argv[2],'w').write('\n'.join((item['url'],item['name'],item['sha256'],str(item['size']))))
PY
ARTIFACT_URL=$(sed -n '1p' "$TMP/artifact-info")
ARTIFACT_NAME=$(sed -n '2p' "$TMP/artifact-info")
ARTIFACT_SHA=$(sed -n '3p' "$TMP/artifact-info")
ARTIFACT_SIZE=$(sed -n '4p' "$TMP/artifact-info")
fetch "$ARTIFACT_URL" "$TMP/$ARTIFACT_NAME"
"$PYTHON" - "$TMP/$ARTIFACT_NAME" "$ARTIFACT_SHA" "$ARTIFACT_SIZE" <<'PY'
import hashlib,os,sys
p,expected,size=sys.argv[1:]
if os.path.getsize(p)!=int(size) or hashlib.file_digest(open(p,'rb'),'sha256').hexdigest()!=expected:
 raise SystemExit('Release archive integrity failed')
PY
"$PYTHON" - "$TMP/$ARTIFACT_NAME" "$TMP" <<'PY'
import sys
from pathlib import Path
import tarfile
with tarfile.open(sys.argv[1],'r:gz') as tar:
 for item in tar.getmembers():
  p=Path(item.name)
  if p.is_absolute() or '..' in p.parts or item.issym() or item.islnk() or item.isdev():
   raise SystemExit('Unsafe archive member')
 tar.extractall(sys.argv[2],filter='data')
PY
VERSION=$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$TMP/manifest.json")
BUNDLE="$TMP/lab-monitor-$VERSION"
[ -f "$BUNDLE/install.sh" ] || { echo 'Verified archive lacks installer.' >&2; exit 3; }
if [ "${LAB_MONITOR_UNATTENDED:-0}" != 1 ]; then
  [ -r /dev/tty ] || { echo 'Interactive installation requires a controlling terminal.' >&2; exit 2; }
  exec </dev/tty
fi
sh "$BUNDLE/install.sh" "$BUNDLE"
