#!/bin/zsh -f
set -eu
umask 077
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
exec /usr/bin/python3 -IB "${0:A:h}/desk.py" "$@"
