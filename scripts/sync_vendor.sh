#!/bin/sh
# Copy the library into the custom component so HACS installs are self-contained.
set -e
cd "$(dirname "$0")/.."
rm -rf custom_components/devismart/pydevismart
rsync -a --exclude '__pycache__' --exclude 'cli.py' --exclude '__main__.py' pydevismart/ custom_components/devismart/pydevismart/
echo "vendored pydevismart into custom_components/devismart/pydevismart"
