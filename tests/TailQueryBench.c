/* Measure a reserved view through the Windows API. The file stays at 164 KiB. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>

__declspec(dllimport) LONG NTAPI NtCreateSection(HANDLE *, ACCESS_MASK, void *, LARGE_INTEGER *,
                                                 ULONG, ULONG, HANDLE);
__declspec(dllimport) LONG NTAPI NtMapViewOfSection(HANDLE, HANDLE, void **, ULONG_PTR, SIZE_T,
                                                    LARGE_INTEGER *, SIZE_T *, ULONG, ULONG, ULONG);

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "Failed line %d\n", __LINE__); return 1; } } while (0)
#define INITIAL (164 * 1024)
#define N 501

static int compare(const void *a, const void *b)
{
    LONGLONG x = *(const LONGLONG *)a, y = *(const LONGLONG *)b;
    return (x > y) - (x < y);
}

static int measure(BYTE *base, SIZE_T offset, SIZE_T bytes, DWORD state)
{
    LARGE_INTEGER start, end, scale;
    LONGLONG samples[N];
    MEMORY_BASIC_INFORMATION info;

    CHECK(QueryPerformanceFrequency(&scale));
    for (int i = -12; i < N; i++)
    {
        QueryPerformanceCounter(&start);
        SIZE_T n = VirtualQuery(base + offset, &info, sizeof(info));
        QueryPerformanceCounter(&end);
        CHECK(n == sizeof(info) && info.AllocationBase == base && info.BaseAddress == base + offset);
        CHECK(info.State == state && info.RegionSize == bytes && info.Type == MEM_MAPPED);
        CHECK(info.Protect == (state == MEM_COMMIT ? PAGE_READONLY : 0));
        if (i >= 0) samples[i] = end.QuadPart - start.QuadPart;
    }
    qsort(samples, N, sizeof(*samples), compare);
    printf("offset=%llu bytes=%llu n=%d p50us=%.2f p95us=%.2f\n", offset, bytes, N,
           samples[N / 2] * 1e6 / scale.QuadPart, samples[N * 95 / 100] * 1e6 / scale.QuadPart);
    return 0;
}

int main(void)
{
    char path[MAX_PATH], temp[MAX_PATH];
    HANDLE file, section;
    const SIZE_T sizes[] = {1u << 20, (SIZE_T)4 << 30, (SIZE_T)100 << 30};

    CHECK(GetTempPathA(sizeof(path), path) && GetTempFileNameA(path, "rng", 0, temp));
    file = CreateFileA(temp, GENERIC_READ | GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                       FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, NULL);
    CHECK(file != INVALID_HANDLE_VALUE);
    CHECK(SetFilePointer(file, INITIAL, NULL, FILE_BEGIN) == INITIAL && SetEndOfFile(file));
    CHECK(!NtCreateSection(&section, SECTION_MAP_READ, NULL, NULL, PAGE_READWRITE, SEC_RESERVE, file));

    for (unsigned int i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++)
    {
        /* The original walk depends on position inside a 4 GiB protection table.
         * Use a fixed alignment, and report failure if no such view fits. */
        SIZE_T bytes = sizes[i];
        void *base = NULL;
        for (SIZE_T j = 1; j <= 8; j++)
        {
            void *wanted = (void *)(j << 40);
            base = wanted;
            bytes = sizes[i];
            if (!NtMapViewOfSection(section, GetCurrentProcess(), &base, 0, 0, NULL, &bytes, 2,
                                    MEM_RESERVE, PAGE_READONLY))
            {
                CHECK(base == wanted);
                break;
            }
            base = NULL;
        }
        CHECK(base && bytes == sizes[i]);
        printf("view=%llu aligned=4GiB\n", bytes);
        CHECK(!measure(base, 0, INITIAL, MEM_COMMIT));
        CHECK(!measure(base, INITIAL, bytes - INITIAL, MEM_RESERVE));
        CHECK(!measure(base, bytes - 4096, 4096, MEM_RESERVE));
        CHECK(UnmapViewOfFile(base));
    }
    CHECK(GetFileSize(file, NULL) == INITIAL && CloseHandle(section) && CloseHandle(file));
    return 0;
}
