#!/bin/sh
# Compile the reviewed local patch's additions in isolation. Never download or apply a patch here.
set -eu
patch=${1:?usage: sh check44.sh path/to/44-allocator-reuse.patch}
here=$(dirname "$0")
dir=$(mktemp -d "${TMPDIR:-/tmp}/check44.XXXXXXXX")
trap 'rm -rf "$dir"' EXIT
trap 'exit 1' INT TERM HUP
export TMPDIR="$dir"
awk '/^@@ / {print "@@"; next} /^\+\+\+ / {next} /^[+ ]/ {print substr($0,2)} /^$/ {print}' "$patch" > "$dir/post"

# Match one contiguous fragment by its first and last lines. Fail on drift.
take() {
  awk -v a="$2" -v b="$3" '
    index($0,a)==1 {on=1; found++}
    on && $0=="@@" {exit 1}
    on {print}
    on && $0==b {on=0}
    END {if (found!=1 || on) {print "Missing or ambiguous fragment " a > "/dev/stderr"; exit 1}}
  ' "$dir/post" > "$dir/$1.inc"
}
take uav 'struct ClearUAVPrograms {' '};'
take rtv 'struct ClearRTVPrograms {' '};'
take table '  struct ClearPrograms {' '  } clear_programs;'
take policy 'bool reusePrograms()' '}'
take stats 'bool allocatorStats()' '}'
take drop '    clear_programs.compute = {};' '    clear_programs.graphics = {};'
take create '  const bool share = reusePrograms();' '}'
take factory '    auto command_allocator = Com(new MTLD3D12CommandAllocatorImpl(' '}'
take grow 'MTLD3D12CommandAllocatorImpl::GrowCopyStorage(' '}'
take map 'MTLD3D12CommandAllocatorImpl::MapArgumentHeap()' '}'
take init 'MTLD3D12CommandAllocatorImpl::Initialize()' '  gpu_heap_offset_ = 0;'
take pre '  PreBlit(UINT immediate_words' '      StartCommandListPass<BlitEncoderData>();'
take write '    if (!pParams || !Count' '    if (!PreBlit(Count)) return;'
# Inject only rendezvous points. The atomic load, CAS and publication remain intact.
awk '
  /^  const bool seed =/ {print "  if (race) { assert(status==Cache::Empty); beforeCas(); }"; a++}
  /^  if \(status == Cache::Ready\)/ {print "  if (race) { decision(seed, status==Cache::Building, status==Cache::Ready); }"; b++}
  {print}
  END {if (a!=1 || b!=1) exit 1}
' "$dir/create.inc" > "$dir/ctor.inc"
for part in uav rtv; do
  awk '/^  WMT::Reference</ {sub(/;$/,"",$2);print $2 " = makeHandle();"}' "$dir/$part.inc" > "$dir/fill_$part.inc"
done
# Both Close and Reset must report the sticky error.
awk '/^    if \(packet_exhausted_\)$/ {getline; if ($0!="      return E_OUTOFMEMORY;") exit 1; n++}
     END {if (n!=2) exit 1}' "$dir/post"
set -- -O2
if [ "${SANITIZE:-0}" = 1 ]; then
  set -- -O1 -fsanitize=address,undefined -fno-sanitize-recover=all
fi
"${CXX:-clang++}" -std=c++20 -Wall -Wextra -Werror -pthread "$@" -I"$dir" "$here/check44.cpp" -o "$dir/check"
"$dir/check"
"$dir/check" verify
"$dir/check" reuse
