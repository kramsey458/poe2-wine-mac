/* Grow a real file between barriers, then let all readers touch one new page.
 * Compile with clang -fms-extensions -O2 -Wall -Werror and link -lntdll. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>

__declspec(dllimport) LONG NTAPI NtCreateSection(HANDLE *, ACCESS_MASK, void *, LARGE_INTEGER *,
                                                 ULONG, ULONG, HANDLE);
__declspec(dllimport) LONG NTAPI NtMapViewOfSection(HANDLE, HANDLE, void **, ULONG_PTR, SIZE_T,
                                                    LARGE_INTEGER *, SIZE_T *, ULONG, ULONG, ULONG);

#define check(e) do { if (!(e)) { fprintf(stderr, "line %d: %s failed, error %lu\n", __LINE__, #e, GetLastError()); \
    return 1; } } while (0)
#define WIDTH 8
#define ROUNDS 48
#define STEP 65536
#define INITIAL (164 * 1024)

static SYNCHRONIZATION_BARRIER barrier;
static volatile LONG faults, wrong;
static BYTE *pages;
static BOOL writable;

__declspec(noinline) static BYTE access_byte(volatile BYTE *address, DWORD store)
{
    if (store) *address = (BYTE)store;
    return *address;
}

static DWORD WINAPI touch(void *arg)
{
    const DWORD slot = (DWORD)(UINT_PTR)arg;
    for (DWORD i = 1; i <= ROUNDS; ++i)
    {
        BYTE *last = pages + INITIAL + i * STEP - 1;
        EnterSynchronizationBarrier(&barrier, 0);
        __try
        {
            if (writable && access_byte(last - slot, slot) != slot) InterlockedIncrement(&wrong);
            if (access_byte(last, 0) != i) InterlockedIncrement(&wrong);
        }
        __except (GetExceptionCode() == EXCEPTION_ACCESS_VIOLATION ? EXCEPTION_EXECUTE_HANDLER : EXCEPTION_CONTINUE_SEARCH)
        {
            InterlockedIncrement(&faults);
        }
        EnterSynchronizationBarrier(&barrier, 0);
    }
    return 0;
}

static DWORD probe(BYTE *p, DWORD value)
{
    __try { access_byte(p, value); }
    __except (EXCEPTION_EXECUTE_HANDLER) { return GetExceptionCode(); }
    return 0;
}

static int exercise(BOOL write)
{
    HANDLE file, section, workers[WIDTH];
    char path[MAX_PATH], temp[MAX_PATH];
    DWORD old, access = write ? PAGE_READWRITE : PAGE_READONLY;
    SIZE_T size = (SIZE_T)100 << 30;
    void *base = NULL;
    check(GetTempPathA(sizeof(path), path));
    check(GetTempFileNameA(path, "rng", 0, temp));
    file = CreateFileA(temp, GENERIC_READ | GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                       FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, NULL);
    check(file != INVALID_HANDLE_VALUE);
    check(SetFilePointer(file, INITIAL, NULL, FILE_BEGIN) == INITIAL && SetEndOfFile(file));
    check(!NtCreateSection(&section, SECTION_MAP_READ | (write ? SECTION_MAP_WRITE : 0),
                           NULL, NULL, PAGE_READWRITE, SEC_RESERVE, file));
    check(!NtMapViewOfSection(section, GetCurrentProcess(), &base, 0, 0, NULL,
                              &size, 2, MEM_RESERVE, access));
    check(CloseHandle(section));
    pages = base;
    writable = write;
    faults = wrong = 0;
    check(probe(pages, 0) == 0);
    check(probe(pages + INITIAL, 0) == EXCEPTION_ACCESS_VIOLATION);
    check(InitializeSynchronizationBarrier(&barrier, WIDTH + 1, 5000));
    for (UINT_PTR i = 0; i < WIDTH; ++i)
        check((workers[i] = CreateThread(NULL, 0, touch, (void *)(i + 1), 0, NULL)));
    for (DWORD i = 1; i <= ROUNDS; ++i)
    {
        DWORD n, last = INITIAL + i * STEP - 1;
        BYTE value = (BYTE)i;
        check(SetFilePointer(file, last, NULL, FILE_BEGIN) == last);
        check(WriteFile(file, &value, 1, &n, NULL) && n == 1);
        EnterSynchronizationBarrier(&barrier, 0);
        EnterSynchronizationBarrier(&barrier, 0);
    }
    check(WaitForMultipleObjects(WIDTH, workers, TRUE, 5000) == WAIT_OBJECT_0);
    DeleteSynchronizationBarrier(&barrier);
    for (int i = 0; i < WIDTH; ++i) check(CloseHandle(workers[i]));
    printf("synchronized %s=%d faults=%ld wrong=%ld\n", write ? "writes" : "reads", ROUNDS * WIDTH, faults, wrong);

    BYTE *grown = pages + INITIAL + STEP - 1;
    BYTE *tail = pages + INITIAL + ROUNDS * STEP;
    check(probe(tail, 0) == EXCEPTION_ACCESS_VIOLATION && probe(tail, 1) == EXCEPTION_ACCESS_VIOLATION);
    check(VirtualProtect(grown, 1, PAGE_NOACCESS, &old) && old == access);
    check(probe(grown, 0) == EXCEPTION_ACCESS_VIOLATION);
    check(VirtualProtect(grown, 1, PAGE_READONLY | PAGE_GUARD, &old));
    check(probe(grown, 0) == EXCEPTION_GUARD_PAGE);
    check(probe(grown, 0) == 0 && *grown == 1);
    check(probe(grown, 3) == EXCEPTION_ACCESS_VIOLATION && *grown == 1);
    check(GetFileSize(file, NULL) == INITIAL + ROUNDS * STEP);
    check(UnmapViewOfFile(base) && CloseHandle(file));
    return faults || wrong ? 3 : 0;
}

int main(void)
{
    int a = exercise(FALSE);
    int b = exercise(TRUE);
    if (a || b) return a ? a : b;
    puts("PASSED concurrent file growth, read and write rights, guard page, EOF");
    return 0;
}
