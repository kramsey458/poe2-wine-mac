/* Exercise incremental file mappings using a private temporary file. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>

__declspec(dllimport) LONG NTAPI NtCreateSection(HANDLE *, ACCESS_MASK, void *, LARGE_INTEGER *,
                                                 ULONG, ULONG, HANDLE);
__declspec(dllimport) LONG NTAPI NtMapViewOfSection(HANDLE, HANDLE, void **, ULONG_PTR, SIZE_T,
                                                    LARGE_INTEGER *, SIZE_T *, ULONG, ULONG, ULONG);

#define check(expr) do { if (!(expr)) { \
    fprintf(stderr, "line %d: %s failed, error %lu\n", __LINE__, #expr, GetLastError()); \
    return 1; \
} } while (0)

#define RESERVED ((SIZE_T)100 << 30)

static LONG map(HANDLE section, void **base, ULONG how, DWORD access, ULONG offset)
{
    LARGE_INTEGER start = {.QuadPart = offset};
    SIZE_T bytes = RESERVED;
    *base = NULL;
    return NtMapViewOfSection(section, GetCurrentProcess(), base, 0, 0, &start, &bytes, 2, how, access);
}

static BOOL region(void *addr, DWORD state, DWORD access, SIZE_T bytes)
{
    MEMORY_BASIC_INFORMATION info;
    return VirtualQuery(addr, &info, sizeof(info)) == sizeof(info) && info.State == state &&
           info.Protect == access && info.RegionSize == bytes;
}

int main(void)
{
    char path[MAX_PATH], name[MAX_PATH];
    MEMORY_BASIC_INFORMATION info;
    HANDLE file, section;
    unsigned char *view, *reader, value;
    SIZE_T bytes;
    DWORD n, old;
    void *base;

    check(GetTempPathA(sizeof(path), path));
    check(GetTempFileNameA(path, "map", 0, name));
    file = CreateFileA(name, GENERIC_READ | GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                       FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, NULL);
    check(file != INVALID_HANDLE_VALUE);
    check(SetFilePointer(file, 0x400, NULL, FILE_BEGIN) == 0x400 && SetEndOfFile(file));
    check(NtCreateSection(&section, SECTION_MAP_READ, NULL, NULL, PAGE_READWRITE, SEC_RESERVE, file) == 0);
    check((ULONG)map(section, &base, 0, PAGE_READONLY, 0) == 0xc000001fUL); /* INVALID_VIEW_SIZE */
    check(map(section, &base, MEM_RESERVE, PAGE_READWRITE, 0) < 0);
    check(map(section, &base, MEM_RESERVE, PAGE_READONLY, 0) == 0);
    view = base;
    check(CloseHandle(section));
    check(GetFileSize(file, NULL) == 0x400);
    check(VirtualAlloc(view, 0x500, MEM_COMMIT, PAGE_READONLY) == view);
    check(GetFileSize(file, NULL) == 0x1000);
    check(VirtualAlloc(view, 0x1100, MEM_COMMIT, PAGE_READONLY) == view);
    check(GetFileSize(file, NULL) == 0x2000);
    check(VirtualQuery(view + 0x2000, &info, sizeof(info)) == sizeof(info));
    check(info.State == MEM_RESERVE && info.Type == MEM_MAPPED);
    check(!VirtualProtect(view + 0x2000, 1, PAGE_READONLY, &old));
    check(!VirtualAlloc(view + 0x2000, 1, MEM_COMMIT, PAGE_READWRITE));
    check(!VirtualAlloc(view + 0x2000, 1, MEM_COMMIT, PAGE_EXECUTE_READ));
    check(GetFileSize(file, NULL) == 0x2000);
    /* The tail is one region up to the end of the view, whatever the committed pages look like. */
    check(region(view + 0x2000, MEM_RESERVE, 0, RESERVED - 0x2000));
    check(region(view + 0x12345678, MEM_RESERVE, 0, RESERVED - 0x12345000));
    check(VirtualProtect(view + 0x1000, 1, PAGE_NOACCESS, &old) && old == PAGE_READONLY);
    check(region(view, MEM_COMMIT, PAGE_READONLY, 0x1000));
    check(region(view + 0x1000, MEM_COMMIT, PAGE_NOACCESS, 0x1000));
    check(region(view + 0x2000, MEM_RESERVE, 0, RESERVED - 0x2000));
    /* A query is the first to notice that the file grew, here to a partial page. */
    value = 71;
    check(SetFilePointer(file, 0x3000, NULL, FILE_BEGIN) == 0x3000);
    check(WriteFile(file, &value, 1, &n, NULL) && n == 1 && GetFileSize(file, NULL) == 0x3001);
    check(region(view + 0x2000, MEM_COMMIT, PAGE_READONLY, 0x2000) && view[0x3000] == 71);
    check(region(view + 0x1000, MEM_COMMIT, PAGE_NOACCESS, 0x1000));
    check(region(view + 0x4000, MEM_RESERVE, 0, RESERVED - 0x4000));
    check(!VirtualProtect(view + 0x3000, 0x2000, PAGE_READONLY, &old));
    check(VirtualProtect(view + 0x1000, 1, PAGE_READONLY, &old) && old == PAGE_NOACCESS);
    check(VirtualAlloc(view + 0x10000, 1, MEM_COMMIT, PAGE_READONLY) == view + 0x10000);
    check(GetFileSize(file, NULL) == 0x11000);
    value = 72;
    check(SetFilePointer(file, 0x10007, NULL, FILE_BEGIN) == 0x10007);
    check(WriteFile(file, &value, 1, &n, NULL) && n == 1 && view[0x10007] == 72);
    check(VirtualAlloc(view, 1, MEM_COMMIT, PAGE_READONLY) == view);
    check(GetFileSize(file, NULL) == 0x11000 && view[0x10007] == 72);
    check(UnmapViewOfFile(view));
    /* Ordinary memory allocated after the reservation is gone must not be mistaken for its tail. */
    check((view = VirtualAlloc(NULL, 0x20000, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE)) != NULL);
    check(region(view + 0x1f000, MEM_COMMIT, PAGE_READWRITE, 0x1000));
    check(VirtualFree(view, 0, MEM_RELEASE));

    check(NtCreateSection(&section, SECTION_MAP_READ, NULL, NULL, PAGE_READONLY, SEC_RESERVE, file) == 0);
    check(map(section, &base, MEM_RESERVE, PAGE_READONLY, 0) < 0);
    check(CloseHandle(section));
    check(NtCreateSection(&section, SECTION_MAP_READ, NULL, NULL, PAGE_READWRITE, SEC_COMMIT, file) == 0);
    check(map(section, &base, MEM_RESERVE, PAGE_READONLY, 0) < 0);
    check(CloseHandle(section));
    check(GetFileSize(file, NULL) == 0x11000);

    check(NtCreateSection(&section, SECTION_MAP_READ | SECTION_MAP_WRITE, NULL,
                          NULL, PAGE_READWRITE, SEC_RESERVE, file) == 0);
    check(map(section, &base, MEM_RESERVE, PAGE_READONLY, 0x10000) == 0);
    reader = base;
    check(map(section, &base, MEM_RESERVE, PAGE_READWRITE, 0x10000) == 0);
    view = base;
    check(view[7] == 72);
    check(VirtualAlloc(view + 0x1000, 4096, MEM_COMMIT, PAGE_READWRITE) == view + 0x1000);
    check(GetFileSize(file, NULL) == 0x12000);
    view[0x1000] = 99;
    check(reader[0x1000] == 99);  /* a second mapping observes the growth */
    check(VirtualQuery(reader + 0x1000, &info, sizeof(info)) == sizeof(info));
    check(info.State == MEM_COMMIT && info.Protect == PAGE_READONLY);
    check(FlushViewOfFile(view + 4096, 0));
    check(UnmapViewOfFile(reader));
    check(UnmapViewOfFile(view));
    check(SetFilePointer(file, 0x11000, NULL, FILE_BEGIN) == 0x11000);
    check(ReadFile(file, &value, 1, &n, NULL) && n == 1 && value == 99);
    /* A second view through the original section must see the new EOF. */
    bytes = 0;
    base = NULL;
    check(NtMapViewOfSection(section, GetCurrentProcess(), &base, 0, 0, NULL, &bytes, 2, MEM_RESERVE, PAGE_READONLY) == 0);
    check(bytes == 0x12000);
    check(VirtualAlloc(base, 4096, MEM_COMMIT, PAGE_READONLY) == base);
    check(UnmapViewOfFile(base));
    bytes = 0x12000;
    base = NULL;
    check(NtMapViewOfSection(section, GetCurrentProcess(), &base, 0, 0, NULL, &bytes, 2, MEM_RESERVE, PAGE_READONLY) == 0);
    check(VirtualAlloc(base, bytes, MEM_COMMIT, PAGE_READONLY) == base);
    check(GetFileSize(file, NULL) == bytes && ((unsigned char *)base)[0x11000] == 99);
    check(UnmapViewOfFile(base));
    check(CloseHandle(section));
    check(CloseHandle(file));
    puts("PASSED reserved views, rights, EOF growth across views, writes, offsets and re-commit");
    return 0;
}
