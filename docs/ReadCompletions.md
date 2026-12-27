# Overlapped file reads in the DXMT experiment

When a game reads thousands of small pieces of a file, Wine can spend longer looking for a listener than returning the bytes. The optional **read tickets** experiment lets Wine skip that lookup only while the file has no completion port. The application still receives its bytes, status and event signal. A game using completion ports or memory-mapped files can see little or no benefit.

## Try it

Use a fresh `--lab-grid` Wine build and a separate profile from the [Terminal instructions](../labs/dxmt/Play.md). Existing profiles stay on their own Wine build. Adding the switch to an older build fails the check. Changing only the DXMT graphics driver cannot add this feature.

```sh
python3 -IB labs/dxmt/play.py check --profile "$PROFILE" --source-sha256 "$SOURCE_SHA" --read-tickets
python3 -IB labs/dxmt/play.py play  --profile "$PROFILE" --source-sha256 "$SOURCE_SHA" --read-tickets
```

Omit `--read-tickets` on the next run to restore the normal path. This switch defaults to off and applies only to the Terminal experiment. It leaves graphics settings, game files and other Wine installations alone.

## What changed

For overlapped regular files, Wine normally finishes a read on the calling thread and then asks its server whether it needs to queue a completion packet. [This patch](../engine/read-tickets.patch) can omit the last request.

- The server gives a cached file descriptor a unique 32-bit number in an optional reply. The client can see a read-only, shared 64 KiB table of live numbers for the session. The server invalidates the number before associating a completion port, including associations made through duplicate handles in other processes.
- The client also checks a local generation on each side of the decision. A recycled Windows handle cannot inherit a stale approval. The first read through an uncached handle still goes to the server.
- Only successful reads and end-of-file results qualify. Failed mappings, uncertain identities, full tables and exhausted counters use Wine’s original path. The server keeps the fixed request and reply structures intact. No credentials, filenames or file contents enter the table.

## Reproduce without the game

From the repository root, build grid Wine once as described above. Set `BUILD` to its absolute build directory. Run on a local disk using a temporary prefix and the compiler that built Wine.

```sh
BUILD="$PWD/grid-wine"
SCRATCH="$(mktemp -d)" || exit 1
"$BUILD/llvm/bin/x86_64-w64-mingw32-clang" -fms-extensions -O2 -Wall -Werror \
  tests/ReadCompletionCheck.c -lntdll -o "$SCRATCH/ReadCompletionCheck.exe" || exit 1
(
  cd "$SCRATCH" || exit 1
  export WINEPREFIX="$SCRATCH/Prefix"
  for mode in 0 1
  do
    POE_WINE_READ_TICKETS="$mode" "$BUILD/engine/bin/wine" ./ReadCompletionCheck.exe --wrap || exit 1
    "$BUILD/engine/bin/wineserver" -w || exit 1
  done
)
```

The [probe](../tests/ReadCompletionCheck.c) cycles over a warm 1 MiB file and reads 32 MiB per mode. It measures only the time inside `ReadFile`. Waiting, byte verification, handle reuse, port delivery and the extra table rollover check are outside the timer. A tagged event deliberately suppresses completion packets and serves as a control.

On one M5 Pro, using the same clean build in two fresh prefixes, 8,192 ordinary 4 KiB calls took 60.08 ms with the option off and 10.05 ms with it on. The tagged control took 9.99 and 10.02 ms. For 512 ordinary 64 KiB calls the totals were 5.75 and 1.28 ms. Both modes delivered every expected completion after port attachment. A separate 58,880-call run **with** a port took 509 and 534 ms, with no shortcut expected. These are synthetic call timings. They do not establish the read pattern or pause length in PoE 2.
