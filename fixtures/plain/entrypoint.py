"""An example branch-owned entrypoint; arguments remain separate strings."""
import argparse

parser = argparse.ArgumentParser()
parser.add_argument('--label', default='hello')
parser.add_argument('--fail', action='store_true')
args = parser.parse_args()
print(f'Received: {args.label}')
raise SystemExit(7 if args.fail else 0)
