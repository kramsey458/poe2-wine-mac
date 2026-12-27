/* Wine x64 regular-file read completions. Build with clang -O2 -Wall -Werror.
 * Run in a disposable writable directory. Compare separate processes with
 * POE_WINE_READ_TICKETS unset and set to 1. Add --wrap for registration churn.
 * The timing comparison is informational. No particular speed is required. */
#define _WIN32_WINNT 0x0601
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "line %d: %s failed, error %lu\n", __LINE__, #expr, GetLastError()); \
    ExitProcess(1); } } while (0)
#define SHARE (FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE)
enum { LOCAL = 11, REMOTE = 12, MARK = 13, GROUP = 32 };

static HANDLE master, event, port;
static BYTE data[1024 * 1024], buffer[65536];
static OVERLAPPED ov;
static LONGLONG frequency;
static ULONGLONG deadline;

static HANDLE reader(void)
{
    HANDLE file = ReOpenFile(master, GENERIC_READ, SHARE, FILE_FLAG_OVERLAPPED);
    CHECK(file != INVALID_HANDLE_VALUE);
    return file;
}

static HANDLE duplicate(HANDLE h, BOOL inherit, DWORD flags)
{
    HANDLE copy, proc = GetCurrentProcess();
    CHECK(DuplicateHandle(proc, h, proc, &copy, 0, inherit, flags | DUPLICATE_SAME_ACCESS));
    return copy;
}

/* A sentinel queued after the completed operation catches unwanted or duplicate packets. */
static void check_empty(void)
{
    DWORD bytes;
    ULONG_PTR key;
    OVERLAPPED *done;
    CHECK(PostQueuedCompletionStatus(port, 0, MARK, NULL));
    CHECK(GetQueuedCompletionStatus(port, &bytes, &key, &done, 2000));
    CHECK(!bytes && key == MARK && !done);
}

static LONGLONG read_once(HANDLE file, DWORD offset, DWORD length, BOOL tag, ULONG_PTR key)
{
    CHECK(offset <= sizeof(data) && length <= sizeof(buffer));
    DWORD got = MAXDWORD, expected = min(length, (DWORD)sizeof(data) - offset);
    BOOL eof = length && !expected;
    LARGE_INTEGER start, stop;
    CHECK(GetTickCount64() < deadline);
    memset(buffer, 0xa5, length);
    memset(&ov, 0, sizeof(ov));
    ov.Offset = offset;
    ov.hEvent = (HANDLE)((ULONG_PTR)event | tag);
    CHECK(ResetEvent(event));
    CHECK(QueryPerformanceCounter(&start));
    BOOL ok = ReadFile(file, buffer, length, NULL, &ov);
    DWORD error = ok ? 0 : GetLastError();
    CHECK(QueryPerformanceCounter(&stop));
    CHECK(ok || error == ERROR_IO_PENDING);
    CHECK(WaitForSingleObject(event, 2000) == WAIT_OBJECT_0);
    if (key && !tag) {
        ULONG_PTR actual = 0;
        OVERLAPPED *done = NULL;
        ok = GetQueuedCompletionStatus(port, &got, &actual, &done, 2000);
        CHECK(eof ? (!ok && GetLastError() == ERROR_HANDLE_EOF) : ok);
        CHECK(got == expected && actual == key && done == &ov);
    }
    got = MAXDWORD;
    ok = GetOverlappedResult(file, &ov, &got, FALSE);
    CHECK(eof ? (!ok && GetLastError() == ERROR_HANDLE_EOF) : ok);
    CHECK(got == expected && !memcmp(buffer, data + offset, got));
    if (key) check_empty();
    return stop.QuadPart - start.QuadPart;
}

/* Equal offsets, reversed precedence in adjacent groups. The low event bit
 * suppresses completion-port delivery while retaining ordinary event signaling. */
static void measure(HANDLE file, DWORD size)
{
    unsigned groups = (32u * 1024 * 1024) / (size * GROUP), faster = 0;
    LONGLONG total[2] = {0}, peak[2] = {0};
    for (unsigned tag = 0; tag < 2; tag++) read_once(file, 0, size, tag, 0);
    for (unsigned g = 0; g < groups; g++) {
        LONGLONG ticks[2] = {0};
        for (unsigned k = 0; k < 2; k++) {
            unsigned tag = k ^ (g & 1);
            for (unsigned i = 0; i < GROUP; i++) {
                DWORD offset = ((g * GROUP + i) * size) % sizeof(data);
                LONGLONG t = read_once(file, offset, size, tag, 0);
                ticks[tag] += t;
                if (t > peak[tag]) peak[tag] = t;
            }
            total[tag] += ticks[tag];
        }
        faster += ticks[1] < ticks[0];
    }
    double ms = 1000.0 / frequency;
    printf("read bytes=%lu calls_per_mode=%u ordinary_ms=%.3f tagged_ms=%.3f "
           "ordinary_max_ms=%.3f tagged_max_ms=%.3f tagged_faster=%u/%u\n",
           size, groups * GROUP, total[0] * ms, total[1] * ms, peak[0] * ms, peak[1] * ms,
           faster, groups);
}

/* Restrict inheritance to two aliases. Wait for association and child exit
 * before the original handle is used again. No ambiguous in-flight reads. */
static void attach_remote(HANDLE file)
{
    static WCHAR exe[32768];
    WCHAR command[128];
    STARTUPINFOEXW si = {0};
    PROCESS_INFORMATION pi = {0};
    HANDLE list[] = {duplicate(file, TRUE, 0), duplicate(port, TRUE, 0)};
    SIZE_T bytes = 0;
    DWORD length = GetModuleFileNameW(NULL, exe, 32768), code;
    CHECK(length && length < 32768);
    CHECK(swprintf(command, 128, L"read-check --attach %llu %llu",
                    (ULONG_PTR)list[0], (ULONG_PTR)list[1]) > 0);
    si.StartupInfo.cb = sizeof(si);
    InitializeProcThreadAttributeList(NULL, 1, 0, &bytes);
    CHECK(bytes && (si.lpAttributeList = malloc(bytes)));
    CHECK(InitializeProcThreadAttributeList(si.lpAttributeList, 1, 0, &bytes));
    CHECK(UpdateProcThreadAttribute(si.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                    list, sizeof(list), NULL, NULL));
    CHECK(CreateProcessW(exe, command, NULL, NULL, TRUE, EXTENDED_STARTUPINFO_PRESENT,
                         NULL, NULL, &si.StartupInfo, &pi));
    DeleteProcThreadAttributeList(si.lpAttributeList);
    free(si.lpAttributeList);
    CHECK(CloseHandle(list[0]) && CloseHandle(list[1]) && CloseHandle(pi.hThread));
    CHECK(WaitForSingleObject(pi.hProcess, 5000) == WAIT_OBJECT_0);
    CHECK(GetExitCodeProcess(pi.hProcess, &code) && !code && CloseHandle(pi.hProcess));
}

static void check_delivery(HANDLE file, ULONG_PTR key)
{
    for (int tag = 0; tag < 2; tag++) {
        read_once(file, 0, 4096, tag, key);
        read_once(file, 0, 0, tag, key);
        read_once(file, sizeof(data) - 7, 4096, tag, key);
        read_once(file, sizeof(data), 4096, tag, key);
    }
}

int main(int argc, char **argv)
{
    BOOL wrap = argc == 2 && !strcmp(argv[1], "--wrap");
    LARGE_INTEGER freq;
    char path[96];
    DWORD wrote;
    unsigned reused = 0;
    if (argc == 4 && !strcmp(argv[1], "--attach")) {
        HANDLE h = (HANDLE)(ULONG_PTR)strtoull(argv[2], NULL, 10);
        HANDLE p = (HANDLE)(ULONG_PTR)strtoull(argv[3], NULL, 10);
        CHECK(GetFileType(h) == FILE_TYPE_DISK && GetFileSize(h, NULL) == sizeof(data));
        CHECK(CreateIoCompletionPort(h, p, REMOTE, 0) == p);
        CHECK(CloseHandle(h) && CloseHandle(p));
        return 0;
    }
    CHECK(argc == 1 || wrap);
    CHECK(QueryPerformanceFrequency(&freq) && (frequency = freq.QuadPart) > 0);
    deadline = GetTickCount64() + (wrap ? 30000 : 15000);
    snprintf(path, sizeof(path), "read-check-%lu-%llu.tmp", GetCurrentProcessId(), GetTickCount64());
    master = CreateFileA(path, GENERIC_WRITE | DELETE, SHARE, NULL, CREATE_NEW, FILE_FLAG_DELETE_ON_CLOSE, NULL);
    CHECK(master != INVALID_HANDLE_VALUE);
    for (unsigned i = 0; i < sizeof(data); i++) data[i] = (BYTE)(i ^ (i >> 8) ^ (i >> 16));
    CHECK(WriteFile(master, data, sizeof(data), &wrote, NULL) && wrote == sizeof(data));
    event = CreateEventW(NULL, TRUE, FALSE, NULL);
    port = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
    CHECK(event && !((ULONG_PTR)event & 1) && port);

    HANDLE local = reader(), plain = reader();
    measure(local, 4096);
    measure(local, 65536);
    check_delivery(local, 0);
    HANDLE alias = duplicate(local, FALSE, 0);
    CHECK(CreateIoCompletionPort(alias, port, LOCAL, 0) == port && CloseHandle(alias));
    check_delivery(local, LOCAL);

    /* Keep the old file object alive while recycling its duplicate's numeric slot. */
    for (unsigned i = 0; i < 128; i++) {
        HANDLE old = duplicate(plain, FALSE, 0);
        read_once(old, 0, 4096, FALSE, 0);
        HANDLE close_me = i & 1 ? duplicate(old, FALSE, DUPLICATE_CLOSE_SOURCE) : old;
        CHECK(CloseHandle(close_me));
        HANDLE next = duplicate(local, FALSE, 0);
        reused += next == old;
        read_once(next, 4096, 4096, FALSE, LOCAL);
        CHECK(CloseHandle(next));
    }
    printf("read reused=%u/128\n", reused);
    CHECK(reused);
    read_once(plain, 0, 4096, FALSE, 0);
    attach_remote(plain);
    check_delivery(plain, REMOTE);
    if (wrap) {
        HANDLE first = reader();
        read_once(first, 0, 1, FALSE, 0);
        /* Slot zero is reserved. Keep the oldest and newest file objects live. */
        for (unsigned i = 0; i < 16382; i++) {
            HANDLE h = reader();
            read_once(h, 0, 1, FALSE, 0);
            CHECK(CloseHandle(h));
        }
        HANDLE last = reader();
        read_once(last, 0, 1, FALSE, 0);
        alias = duplicate(first, FALSE, 0);
        read_once(alias, 0, 1, FALSE, 0);
        CHECK(CreateIoCompletionPort(alias, port, LOCAL, 0) == port && CloseHandle(alias));
        read_once(first, 0, 1, FALSE, LOCAL);
        CHECK(CloseHandle(first));
        CHECK(CreateIoCompletionPort(last, port, LOCAL, 0) == port);
        read_once(last, 0, 1, FALSE, LOCAL);
        CHECK(CloseHandle(last));
    }
    CHECK(CloseHandle(plain) && CloseHandle(local) && CloseHandle(port));
    CHECK(CloseHandle(event) && CloseHandle(master));
    printf("PASS read completion wrap=%d\n", wrap);
    return 0;
}
