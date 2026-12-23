#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 --output-dir PRIVATE_DIR --ip-san HOST_LAN_IP --dns-sans NAME[,NAME...]" >&2
}

out=''
ip_san=''
dns_sans=''
while (($#)); do
  case "$1" in
    --output-dir) out="${2:?}"; shift 2 ;;
    --ip-san) ip_san="${2:?}"; shift 2 ;;
    --dns-sans) dns_sans="${2:?}"; shift 2 ;;
    *) usage; exit 2 ;;
  esac
done
if [[ -z "$out" || -z "$ip_san" || -z "$dns_sans" ]]; then usage; exit 2; fi
command -v openssl >/dev/null || { echo 'OpenSSL is required on the development host.' >&2; exit 1; }
openssl version >/dev/null
python3 - "$ip_san" "$dns_sans" <<'PY'
import ipaddress
import re
import sys
ipaddress.ip_address(sys.argv[1])
names = sys.argv[2].split(',')
if not names or any(not re.fullmatch(r"[A-Za-z0-9.-]+", name) or name.startswith('.') or name.endswith('.') for name in names):
    raise SystemExit('DNS SANs must be comma-separated hostnames')
PY

mkdir -p -- "$(dirname -- "$out")"
out="$(realpath -m -- "$out")"
repo_root="$(cd -- "$(dirname -- "$0")/.." && pwd -P)"
case "$out/" in "$repo_root/"*) echo 'Refusing to place development CA files inside the repository.' >&2; exit 1 ;; esac
if [[ -e "$out" ]]; then echo 'Output directory already exists; refusing to overwrite CA material.' >&2; exit 1; fi
mkdir -m 700 -- "$out"
trap 'rm -f -- "$out/server.ext" "$out/node.csr" "$out/root-ca.srl"' EXIT

openssl genrsa -out "$out/root-ca.key" 3072 >/dev/null 2>&1
openssl req -x509 -new -sha256 -days 1825 -key "$out/root-ca.key" -out "$out/root-ca.pem" \
  -subj '/CN=Lab Monitor Phase 7A.2 Development CA' \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -addext 'subjectKeyIdentifier=hash'
openssl genrsa -out "$out/node.key" 2048 >/dev/null 2>&1
openssl req -new -sha256 -key "$out/node.key" -out "$out/node.csr" -subj '/CN=Lab Monitor LAN Heartbeat Node'
{
  echo 'basicConstraints=critical,CA:FALSE'
  echo 'keyUsage=critical,digitalSignature,keyEncipherment'
  echo 'extendedKeyUsage=serverAuth'
  echo 'subjectKeyIdentifier=hash'
  echo 'authorityKeyIdentifier=keyid,issuer'
  printf 'subjectAltName=IP:%s' "$ip_san"
  IFS=',' read -r -a names <<< "$dns_sans"
  for name in "${names[@]}"; do printf ',DNS:%s' "$name"; done
  echo
} > "$out/server.ext"
openssl x509 -req -sha256 -days 397 -in "$out/node.csr" -CA "$out/root-ca.pem" -CAkey "$out/root-ca.key" \
  -CAcreateserial -out "$out/node.pem" -extfile "$out/server.ext" >/dev/null 2>&1
openssl x509 -in "$out/root-ca.pem" -outform DER -out "$out/root-ca.cer"
cat "$out/node.pem" "$out/root-ca.pem" > "$out/fullchain.pem"
chmod 600 "$out/root-ca.key" "$out/node.key"
chmod 644 "$out/root-ca.pem" "$out/root-ca.cer" "$out/node.pem" "$out/fullchain.pem"
openssl verify -CAfile "$out/root-ca.pem" "$out/node.pem"
echo "Development CA and LAN server certificate created in private directory: $out"
echo 'Keep root-ca.key and node.key outside Git; distribute root-ca.pem only through a trusted channel.'
