#!/bin/zsh -f
# Open this to play. The first time, it asks everything in the first minute and then sets everything up by itself.
# It is a shell script because a new Mac has nothing else yet. labs/dxmt/oneclick.py does the work.
setopt err_exit no_unset pipe_fail extended_glob null_glob
umask 077
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
here=${0:A:h} project=~/poe2-wine-mac lab=~/.poe2-dxmt-lab inputs=~/DXMTInputs
installer=$inputs/PathOfExile2Installer.exe
game_size=156 game_space=180 own_space=15  # GB, December 2026.
page=https://pathofexile2.com/download
terms=https://www.pathofexile.com/legal/terms-of-use-and-privacy-policy
link=https://web.poecdn.com/protected/downloads-poe2/PathOfExile2Installer.exe
last_link="$link?key=2nWVeFmEjuqgOv8Y8HTLqA"  # Used if the page cannot be read.

say() { print -r -- "$1" }
stop() { say $'\n'"Stopped. $1"$'\n'"$2"; exit 1 }

# ---- The place of this project ----

if [[ ${here:t} == poe2-wine-mac-main && ! -e $here/.git ]]; then  # Fresh from GitHub.
  if pgrep -qf 'labs/dxmt/oneclick\.py'; then
    stop "Play PoE 2 is open in another window." "Close the game and that window. Then do this again."
  fi
  if [[ -e $project/.git ]]; then  # Somebody works on it with Git. Only a clean copy moves forward.
    if xcode-select -p >/dev/null 2>&1 && [[ -z "$(git -C $project status --porcelain)" ]] \
        && [[ "$(git -C $project branch --show-current)" == main ]] && git -C $project pull -q --ff-only; then
      exec "$project/Play PoE 2.command" "$@"
    fi
    stop "The folder poe2-wine-mac is a Git copy with changes of its own, so it was left alone." "Update it yourself, or rename it and do this again."
  fi
  if [[ -e $project || -L $project ]]; then
    if [[ -L $project || ! -f "$project/Play PoE 2.command" || ! -f $project/labs/dxmt/oneclick.py ]]; then
      stop "There is already another folder called poe2-wine-mac in your home folder." "Give that folder another name. Then do this again."
    fi
    mkdir -p $lab
    mv $project $lab/old-project-$(date +%Y%m%d-%H%M%S)
  fi
  mv $here $project
  exec "$project/Play PoE 2.command" "$@"
fi

# ---- This Mac ----

if [[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" != 1 ]]; then
  stop "This only works on a Mac with an Apple chip (M1 or newer)." "Your Mac has another chip, so it cannot run the game this way."
elif [[ $(uname -m) != arm64 ]]; then
  stop "Terminal runs in a mode for old programs." "In Finder, select Terminal, press Command and I, and turn off Open using Rosetta. Then open Play PoE 2 again."
elif (( ${$(sw_vers -productVersion)%%.*} < 26 )); then
  stop "This needs macOS 26 or newer." "Open System Settings, General, Software Update, and install it. Then open Play PoE 2 again."
elif [[ $(id -u) == 0 ]]; then
  stop "This is the wrong account." "Open Play PoE 2 in your normal account."
elif [[ ! $HOME =~ '^[A-Za-z0-9/._-]+$' ]]; then
  stop "The name of your home folder has a space or a special letter, and the tools cannot use it." "Use another account on this Mac."
fi

# ---- The first minute ----

ready() { xcode-select -p >/dev/null 2>&1 }  # Apple's tools. Python is one of them.
rosetta() { arch -x86_64 /usr/bin/true 2>/dev/null }
free() { df -k ~ | awk 'END { printf "%d", $4 * 1024 / 1e9 }' }
has_game() {
  if ready; then [[ -n "$(python3 -IB $here/labs/dxmt/oneclick.py --find-game 2>/dev/null)" ]]
  else local found=(~/Path\ of\ Exile\ 2*/Content.ggpk(.L+0)); (( $#found )); fi
}
wrong_screen() {  # The built-in screen that gets the best settings, but not alone or not at its standard size.
  ioreg -rc IOMobileFramebuffer -d1 -w0 | awk 'function done() { found = found || w && h && !x; w = h = x = 0 } /^\+-o/ { done() }
    /"external" = Yes/ { x = 1 } /"DisplayWidth" = 3024$/ { w = 1 } /"DisplayHeight" = 1964$/ { h = 1 } END { done(); exit !found }' || return 1
  [[ "$(osascript -l JavaScript -e 'ObjC.import("AppKit"); const all = $.NSScreen.screens, one = all.objectAtIndex(0);
    [all.count, one.frame.size.width, one.frame.size.height, one.backingScaleFactor].join(" ")')" != "1 1512 982 2" ]]
}
fetch() {  # HTTPS from this address only, without redirects. The signature is checked before anything is used.
  local part=$inputs/.installer.part
  rm -f $part
  speed=$(curl -q --proto '=https' -fsS --connect-timeout 20 --speed-limit 20000 --speed-time 30 --max-time 1800 --max-filesize 200000000 \
    -w '%{speed_download}' -o $part "$1" 2>/dev/null) || return 1
  [[ "$(head -c 2 $part)" == MZ ]] || return 1
  mv $part $installer
}
get_installer() {
  say $'\n'"Getting the installer of the game from Grinding Gear Games. It is small, about 31 MB."
  local current found
  current=$(curl -q --proto '=https' -fsS --connect-timeout 20 --max-time 60 --max-filesize 20000000 $page 2>/dev/null | tr -d '\\' \
    | grep -oE "${link//./\\.}\?key=[A-Za-z0-9_-]+" | sed -n 1p) || true
  if [[ -n $current ]] && fetch $current; then return; fi
  if fetch $last_link; then return; fi
  speed=
  say "The download link has changed, so please help once. The page of the game opens now."
  say "Click the button Windows there. If your Mac asks whether Terminal may see your Downloads, click Allow."
  open $page
  until found=(~/Downloads/PathOfExile2Installer*.exe(.L+1000000om) ~/PathOfExile2Installer*.exe(.L+1000000om)); (( $#found )); do sleep 3; done
  cp $found[1] $inputs/.installer.part
  mv $inputs/.installer.part $installer
}
hours() {  # Minutes as words, rounded up.
  if (( $1 < 100 )); then print -r -- "$(( int(ceil($1 / 10.0)) * 10 )) minutes"; else print -r -- "$(( int(ceil($1 / 60.0)) )) hours"; fi
}

saved=($lab/[0-9a-f](#c64).json) speed=
if (( ! $#saved )); then
  caffeinate -i -w $$ &!  # The Mac stays awake during the setup. For the download of the game, oneclick.py does the same.
  zmodload zsh/mathfunc
  mkdir -p $lab $inputs
  say "Hi! This sets up Path of Exile 2 on your Mac."
  say "First come a few questions, for about a minute. After that you can walk away."
  need=$game_space new=1
  if has_game; then need=$own_space new=; fi
  if [[ ! -e $inputs/grid-wine ]] && (( $(free) < need )); then
    stop "Your Mac has $(free) GB free, and this needs about $need GB." "Delete some big things you do not need. Then open Play PoE 2 again."
  fi
  if [[ -n $new ]]; then
    if [[ ! -e $lab/terms-accepted ]]; then
      say $'\n'"The makers of the game, Grinding Gear Games, have rules. Their page opens in your browser now."
      open $terms
      print -rn -- "Press A if you agree. Press any other key to stop: "
      from=(-u 0)
      if [[ -t 0 ]]; then from=(); fi  # With -u, a real terminal hands over the key only after Return.
      read -k 1 $from key || key=
      say ""
      [[ $key == [aA] ]] || stop "Nothing was installed." "If you change your mind, open Play PoE 2 again."
      print -r -- "$(date) $terms" > $lab/terms-accepted
    fi
    [[ -e $installer ]] || get_installer
  fi
  if wrong_screen; then
    say $'\n'"Please unplug your other screens, open the lid, and choose Default in System Settings, Displays."
    say "This goes on by itself as soon as you did that."
    while wrong_screen; do sleep 3; done
  fi
fi
if ! rosetta; then
  say $'\n'"Your Mac needs Rosetta from Apple to run a Windows game."
  say "Press A and then Return if you agree to Apple's terms."
  softwareupdate --install-rosetta || true
  rosetta || stop "Rosetta is not installed yet." "Open Play PoE 2 again. When Apple asks, press A and then Return."
fi
if ! ready; then
  say $'\n'"Last one: your Mac needs Apple's Command Line Tools. A window from Apple opens now."
  say "Click Install there, and then Agree. If it asks for a password, it is the one that unlocks your Mac."
  say "Clicked Cancel by accident? Close this window and open Play PoE 2 again."
  xcode-select --install >/dev/null 2>&1 || true
fi
if (( ! $#saved )); then
  now="You can walk away now."
  ready || now="When Apple's window shows that it is downloading, you can walk away."
  say $'\n'"That was everything. $now Plug in the charger and leave the lid open."
  say "First your Mac builds what it needs. That took about 11 minutes on a very fast Mac and takes longer on others."
  if [[ -n $new ]]; then
    say "Then the game opens and downloads itself, about $game_size GB."
    if [[ $speed == [1-9]* ]]; then
      minutes=$(( game_size * 1e9 / speed / 60 ))
      say "The small file just now suggests about $(hours $minutes) to $(hours $((2 * minutes))) for that. It is only a guess."
    else
      say "With 100 Mbit per second that takes about 4 hours, with 1000 Mbit about half an hour."
    fi
  fi
fi
until ready; do sleep 5; done
exec python3 -IB $here/labs/dxmt/oneclick.py "$@"
