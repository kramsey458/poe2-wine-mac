#!/bin/zsh -f
# Double-click to play. The first time, this sets everything up by itself.
set -eu
umask 077
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  print "Your Mac needs Apple's Command Line Tools first. A window from Apple opens now."
  print "Click Install there if you agree to Apple's terms. This window then continues by itself."
  print "If you cancelled it, close this window and double-click Play PoE 2 again."
  /usr/bin/xcode-select --install >/dev/null 2>&1 || true
  until /usr/bin/xcode-select -p >/dev/null 2>&1; do /bin/sleep 5; done
fi
exec /usr/bin/python3 -IB "${0:A:h}/labs/dxmt/oneclick.py" "$@"
