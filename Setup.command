#!/bin/zsh
set -eu
umask 077
cd "$(dirname "$0")"
exec /usr/bin/python3 -IB setup/install.py "$@"
