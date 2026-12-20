"""Pin an approved production public key into the POSIX bootstrap template."""
from pathlib import Path
import argparse

parser=argparse.ArgumentParser()
parser.add_argument('--public-key',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
key=args.public_key.read_text().strip()
if 'BEGIN PUBLIC KEY' not in key or 'END PUBLIC KEY' not in key:
    raise SystemExit('PEM public key required')
template=Path('distribution/install.sh').read_text()
args.output.write_text(template.replace('__TRUSTED_RELEASE_PUBLIC_KEY__',key))
args.output.chmod(0o755)
