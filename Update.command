#!/bin/zsh
set -eu
umask 077
exec /usr/bin/python3 -IB "${0:A:h}/setup/install.py" --update-engine "$@"
