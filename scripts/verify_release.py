"""Offline release verification for USB installation."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from installer.release import validate_manifest, verify_signature, verify_artifact

parser=argparse.ArgumentParser()
parser.add_argument('--directory', type=Path, required=True)
parser.add_argument('--trusted-key', type=Path, required=True)
args=parser.parse_args()
manifest=args.directory/'manifest.json'
verify_signature(manifest,args.directory/'release-signature',args.trusted_key)
data=validate_manifest(manifest)
for item in data['artifacts']:
    verify_artifact(data,args.directory/item['name'])
print('Verified release', data['version'])
