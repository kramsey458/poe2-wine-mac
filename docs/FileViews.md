# Growing shader and pipeline caches

The standalone client creates two database files with a small initial size. The Windows database library can reserve a much larger view of each file and ask Windows to extend the file a few pages at a time. Wine previously rejected a view larger than the file even for this request. The game reported an access error for both databases. The same issue is tracked in [Valve's Wine issue 339](https://github.com/ValveSoftware/wine/issues/339).

[The Wine change](../engine/file-reserve.patch) handles this case in the Unix side of ntdll and the Wine server. It requires a file section created with write access and `SEC_RESERVE`, followed by a `MEM_RESERVE` view. A read-only view remains read-only. An ordinary oversized view still fails. The app enables the change for the client with `POE_WINE_FILE_RESERVE=1`. Hold Shift during a normal launch for the compatibility settings.

The reservation consumes address space. Initially only the pages containing the file are accessible. Before a commit exposes more pages, the server checks permissions and bounds and grows the file through the end of that commit. It preserves larger files on repeated commits. The client also checks file growth from other mappings on a query or a fault in the reserved tail. An app closing the section handle does not remove the view. Flushing from a nonzero offset through the end of a reservation stops at the backed portion.

This is scoped to x64 Wine on a Mac with 4 KiB host pages, a local APFS volume and the game's single-writer workload. It does not establish general support for simultaneous external writers, file truncation under a live mapping, network volumes or every database mode. Avoid sharing a live Windows drive between different Wine engines.

## Observations

A separate evaluation profile reached DirectX 12 at 2560 × 1440. The old build left two 8192-byte database files after reporting access errors. The first corrected build opened both. After a normal quit and restart, the game reported 124.0 KB for its shader database and 4.0 KB for pipelines. The shader file occupied 167936 logical bytes on disk. The game reports database payload and maximum addressable size separately.

This establishes persistence. It does not measure a hit rate, shader compilation time, endgame performance or a frame-rate gain. The launcher copies only the two size readings or a generic failure notice to its startup summary.

## Multiple readers

In 0.5.0, a reader that faults on a newly backed page can retry after another thread has already made that page accessible. The retry checks the page, view identity and requested access under Wine’s virtual memory lock. A second fault from the same thread on the same page cannot keep retrying. Existing file permissions, guard pages and the end of the file still apply.

In a local x64 Wine test, eight simultaneous readers visited each of 48 newly backed pages. The earlier engine reported 336 access violations in 384 reads. Eight writers using separate bytes saw 336 in 384 attempts. The corrected build reported zero in both runs. The test uses a temporary file. It measures correctness under contention, without estimating how often the game encounters it.

## Querying the unused address range

A query starting at or beyond the backed prefix now returns the length of the remaining reservation directly. Wine still checks the file for growth first. A query inside the prefix still inspects page permissions. Ordinary memory and server-managed reservations keep their original paths.

[The timing probe](../tests/TailQueryBench.c) maps a 164 KiB file at fixed alignment and checks the start, first unbacked page and final page of 1 MiB, 4 GiB and 100 GiB views. It times 501 complete Windows `VirtualQuery` calls at each position. The placement matters because the original protection tables cover 4 GiB at a time. This measures a particular query, without assuming how often the game uses it.

New DXMT grid builds also include [the query shortcut](../engine/query-tail.patch). In consecutive runs on one Apple silicon Mac with no compiler jobs, the median time to query the first unbacked page of a 4 GiB view fell from 58.1 to 1.2 microseconds. For a 100 GiB view it fell from 58.2 to 1.1 microseconds. A 1 MiB view took about 1.3 microseconds in either build. Both builds passed the growth and concurrent reader checks below. These are timings for one operation on a temporary file. The game’s query frequency is unknown.

## Independent check

[FileViewCheck.c](../tests/FileViewCheck.c) creates a temporary Windows file. It checks rejected operations, partial pages, writes, offsets, two views, repeated commits and a 100 GiB reservation. Compile it with the same LLVM MinGW toolchain as Wine and run in an expendable prefix. No game or Apple graphics files are required.

```sh
"$BUILD/llvm/bin/x86_64-w64-mingw32-clang" -O2 -Wall -Werror tests/FileViewCheck.c -lntdll -o "$SCRATCH/FileViewCheck.exe"
WINEPREFIX="$SCRATCH/Prefix" POE_WINE_FILE_RESERVE=1 "$BUILD/engine/bin/wine" "$SCRATCH/FileViewCheck.exe"
"$BUILD/llvm/bin/x86_64-w64-mingw32-clang" -fms-extensions -O2 -Wall -Werror tests/ConcurrentViewCheck.c -lntdll -o "$SCRATCH/ConcurrentViewCheck.exe"
WINEPREFIX="$SCRATCH/Prefix" POE_WINE_FILE_RESERVE=1 "$BUILD/engine/bin/wine" "$SCRATCH/ConcurrentViewCheck.exe"
"$BUILD/llvm/bin/x86_64-w64-mingw32-clang" -O2 -Wall -Werror tests/TailQueryBench.c -lntdll -o "$SCRATCH/TailQueryBench.exe"
WINEPREFIX="$SCRATCH/Prefix" POE_WINE_FILE_RESERVE=1 "$BUILD/engine/bin/wine" "$SCRATCH/TailQueryBench.exe"
WINEPREFIX="$SCRATCH/Prefix" "$BUILD/engine/bin/wineserver" -w
```

Use an empty local folder for `SCRATCH`. A second test used [LMDB's Windows sources](https://github.com/LMDB/lmdb/tree/74dd6c3ec648c31857fe0a100f11c2a34619e2d7/libraries/liblmdb) with 938 records. Normal writes, reopening from a separate process, fixed-size mapping and writable mapping with explicit sync passed. In the standalone library's plain `MDB_WRITEMAP` case, its metadata write passed an invalid handle to Windows. That combination failed and remains outside the verified cases. The Wine change leaves the game's database options and synchronization policy alone.
