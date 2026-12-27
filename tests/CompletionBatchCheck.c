/* Wine x64. Compile with clang -std=c11 -O2 -Wall -Werror and -lntdll.
 * Run in a disposable writable directory. Only ready-queue removal is timed. */
#define _WIN32_WINNT 0x0601
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    ULONG_PTR key, value;
    union { LONG status; void *pointer; } io;
    ULONG_PTR information;
} Packet;
__declspec(dllimport) LONG NTAPI NtSetIoCompletion(HANDLE, ULONG_PTR, ULONG_PTR, LONG, SIZE_T);
__declspec(dllimport) LONG NTAPI NtRemoveIoCompletionEx(HANDLE, Packet *, ULONG, ULONG *, LARGE_INTEGER *, BOOLEAN);
__declspec(dllimport) LONG NTAPI NtQueryIoCompletion(HANDLE, ULONG, void *, ULONG, ULONG *);
_Static_assert(sizeof(Packet)==32 && sizeof(OVERLAPPED_ENTRY)==32 && sizeof(void *)==8, "x64 only");
#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr,"FAIL completion line %d: %s, error %lu\n",__LINE__,#expr,GetLastError()); \
    ExitProcess(1); } } while (0)
#define BASE 0xe17f824600000000ull
#define EOF_CODE ((LONG)0xc0000011)
enum { WIDTH=64, BANK=960, TOTAL=4*BANK, ONE=256 };
typedef struct {
    ULONG_PTR before;
    union { Packet nt[WIDTH]; OVERLAPPED_ENTRY win[WIDTH]; } u;
    ULONG_PTR after;
} Batch;
static OVERLAPPED cookies[BANK];
static ULONGLONG deadline;
static LONGLONG hz, times[TOTAL];

static LONGLONG now(void)
{
    LARGE_INTEGER t;
    CHECK(QueryPerformanceCounter(&t));
    return t.QuadPart;
}

static HANDLE new_port(void)
{
    HANDLE port=CreateIoCompletionPort(INVALID_HANDLE_VALUE,NULL,0,2);
    CHECK(port);
    return port;
}

static void depth(HANDLE port, ULONG expected)
{
    ULONG value=MAXDWORD, size=0;
    CHECK(!NtQueryIoCompletion(port,0,&value,sizeof(value),&size));
    CHECK(value==expected && size==sizeof(value));
}

static LONG code(unsigned id)
{
    static const DWORD values[]={0,0xc0000120,0x80000005,0,0xc0000011,0x40000001,0};
    return (LONG)values[id%7];
}
static ULONG_PTR value(unsigned id, BOOL win)
{
    return win ? (ULONG_PTR)&cookies[id%BANK] : 0xabcde45600000000ull+id*17u;
}
static ULONG_PTR information(unsigned id) { return 0x1234567880000000ull+id*65537u; }

static void post(HANDLE port, unsigned first, unsigned count, BOOL win)
{
    for (unsigned i=first;i<first+count;i++)
        CHECK(!NtSetIoCompletion(port,BASE+i,value(i,win),code(i),information(i)));
}

/* Guard all bytes beyond the returned entries, including unused requested slots.
 * IOSB.Status and OVERLAPPED_ENTRY.Internal are compared in their low 32 bits. */
static LONGLONG receive(HANDLE port, BOOL win, Batch *out, ULONG count, ULONG expected,
                        BOOL alert, DWORD timeout, DWORD outcome)
{
    ULONG n=MAXDWORD;
    LARGE_INTEGER delay={.QuadPart=-(LONGLONG)timeout*10000};
    LONGLONG start,stop;
    DWORD status;
    CHECK(count<=WIDTH && expected<=count && GetTickCount64()<deadline);
    memset(out,0xa5,sizeof(*out));
    if (win) {
        start=now();
        BOOL ok=GetQueuedCompletionStatusEx(port,out->u.win,count,&n,timeout,alert);
        if (ok) { stop=now(); status=0; }
        else { status=GetLastError(); stop=now(); }
    } else {
        start=now();
        status=(DWORD)NtRemoveIoCompletionEx(port,out->u.nt,count,&n,&delay,(BOOLEAN)alert);
        stop=now();
    }
    CHECK(status==outcome);
    if (status) CHECK(n<=1); /* Wine counts one on timeout/APC. No packet is valid. */
    else CHECK(n==expected);
    CHECK(out->before==0xa5a5a5a5a5a5a5a5ull && out->after==out->before);
    const BYTE *bytes=(const BYTE *)&out->u;
    for (size_t i=expected*sizeof(Packet);i<sizeof(out->u);i++) CHECK(bytes[i]==0xa5);
    return stop-start;
}

static void verify(const Batch *b, unsigned n, unsigned first, BOOL win)
{
    for (unsigned i=0;i<n;i++) {
        unsigned id=first+i;
        if (win) {
            const OVERLAPPED_ENTRY *e=&b->u.win[i];
            CHECK(e->lpCompletionKey==BASE+id && (ULONG_PTR)e->lpOverlapped==value(id,TRUE));
            CHECK((DWORD)e->Internal==(DWORD)code(id) && e->dwNumberOfBytesTransferred==(DWORD)information(id));
        } else {
            const Packet *e=&b->u.nt[i];
            CHECK(e->key==BASE+id && e->value==value(id,FALSE));
            CHECK(e->io.status==code(id) && e->information==information(id));
        }
    }
}

static int order(const void *a,const void *b)
{
    LONGLONG x=*(const LONGLONG *)a,y=*(const LONGLONG *)b;
    return (x>y)-(x<y);
}

static void measure(HANDLE port, unsigned count, BOOL win, BOOL backlog)
{
    Batch b;
    unsigned available=backlog?count:1, total=backlog?TOTAL:ONE, calls=0;
    LONGLONG sum=0;
    post(port,0,available,win);
    receive(port,win,&b,count,available,FALSE,0,0);
    verify(&b,available,0,win);
    depth(port,0);
    for (unsigned i=0;i<total;i+=available) {
        if (!backlog) post(port,i,1,win);
        else if (!(i%BANK)) { post(port,i,BANK,win); depth(port,BANK); }
        times[calls]=receive(port,win,&b,count,available,FALSE,0,0);
        sum+=times[calls++];
        verify(&b,available,i,win);
    }
    depth(port,0);
    CHECK(calls*available==total);
    qsort(times,calls,sizeof(*times),order);
    double us=1e6/hz;
    printf("drain api=%s count=%u ready=%s calls=%u packets=%u sum_ms=%.3f ns_packet=%.1f "
           "p50_us=%.2f p95_us=%.2f max_us=%.2f\n",win?"Win32":"NT",count,backlog?"bank":"one",
           calls,total,us*sum/1000,us*sum*1000/total,us*times[(calls-1)/2],
           us*times[(calls*95-1)/100],us*times[calls-1]);
}

static volatile LONG hits;
static void CALLBACK apc(ULONG_PTR arg) { if (arg==BASE) InterlockedIncrement(&hits); }

static void controls(HANDLE port, BOOL win)
{
    Batch b;
    ULONG req[]={1,4,15,16,32,64};
    ULONG partial[]={1,14,15,16,29,30,31,32,33,63};
    for (unsigned i=0;i<6;i++) receive(port,win,&b,req[i],0,FALSE,0,WAIT_TIMEOUT);
    receive(port,win,&b,64,0,FALSE,3,WAIT_TIMEOUT);
    for (unsigned i=0;i<10;i++) {
        unsigned n=partial[i];
        post(port,3,n,win);
        depth(port,n);
        receive(port,win,&b,64,n,FALSE,0,0);
        verify(&b,n,3,win);
        depth(port,0);
    }
    LONG prior=hits;
    CHECK(QueueUserAPC(apc,GetCurrentThread(),BASE));
    post(port,51,32,win);
    receive(port,win,&b,32,32,FALSE,0,0);
    verify(&b,32,51,win);
    CHECK(hits==prior);
    receive(port,win,&b,64,0,TRUE,0,WAIT_IO_COMPLETION);
    CHECK(hits==++prior);
    /* This thread is already associated. Ready entries take precedence. */
    CHECK(QueueUserAPC(apc,GetCurrentThread(),BASE));
    post(port,11,17,win);
    receive(port,win,&b,64,17,TRUE,0,0);
    verify(&b,17,11,win);
    CHECK(hits==prior && SleepEx(0,TRUE)==WAIT_IO_COMPLETION && hits==prior+1);
    depth(port,0);
}

static void real_file(HANDLE port, BOOL win)
{
    enum { READS=18, TAGGED=7 };
    char path[88];
    DWORD got;
    BYTE src[256],dst[READS][64];
    OVERLAPPED setup={0}, ov[READS]={0};
    HANDLE events[READS];
    Batch b;
    BOOL seen[READS]={0};
    snprintf(path,sizeof(path),"completion-check-%lu-%llu.tmp",GetCurrentProcessId(),GetTickCount64());
    HANDLE h=CreateFileA(path,GENERIC_READ|GENERIC_WRITE|DELETE,0,NULL,CREATE_NEW,
                         FILE_FLAG_OVERLAPPED|FILE_FLAG_DELETE_ON_CLOSE,NULL);
    CHECK(h!=INVALID_HANDLE_VALUE);
    setup.hEvent=CreateEventW(NULL,TRUE,FALSE,NULL);
    CHECK(setup.hEvent);
    for (unsigned i=0;i<sizeof(src);i++) src[i]=(BYTE)(29*i+43);
    CHECK(WriteFile(h,src,sizeof(src),NULL,&setup) || GetLastError()==ERROR_IO_PENDING);
    CHECK(WaitForSingleObject(setup.hEvent,2000)==WAIT_OBJECT_0);
    CHECK(GetOverlappedResult(h,&setup,&got,FALSE) && got==sizeof(src) && CloseHandle(setup.hEvent));
    CHECK(CreateIoCompletionPort(h,port,BASE,0)==port);
    for (unsigned i=0;i<READS;i++) {
        events[i]=CreateEventW(NULL,TRUE,FALSE,NULL);
        CHECK(events[i] && !((ULONG_PTR)events[i]&1));
        ov[i].hEvent=(HANDLE)((ULONG_PTR)events[i]|(i==TAGGED));
        ov[i].Offset=i==READS-1?sizeof(src):i*8;
        CHECK(ReadFile(h,dst[i],sizeof(dst[i]),NULL,&ov[i]) || GetLastError()==ERROR_IO_PENDING);
    }
    for (unsigned i=0;i<READS;i++) CHECK(WaitForSingleObject(events[i],2000)==WAIT_OBJECT_0);
    depth(port,READS-1);
    receive(port,win,&b,64,READS-1,FALSE,0,0);
    for (unsigned i=0;i<READS-1;i++) {
        ULONG_PTR key=win?b.u.win[i].lpCompletionKey:b.u.nt[i].key;
        ULONG_PTR ptr=win?(ULONG_PTR)b.u.win[i].lpOverlapped:b.u.nt[i].value;
        ULONG_PTR n=win?b.u.win[i].dwNumberOfBytesTransferred:b.u.nt[i].information;
        LONG status=win?(LONG)b.u.win[i].Internal:b.u.nt[i].io.status;
        unsigned j=0;
        while (j<READS && ptr!=(ULONG_PTR)&ov[j]) ++j;
        CHECK(j<READS && j!=TAGGED && !seen[j] && key==BASE);
        CHECK(n==(j==READS-1?0:sizeof(dst[j])) && status==(j==READS-1?EOF_CODE:0));
        seen[j]=TRUE;
    }
    for (unsigned i=0;i<READS;i++) {
        CHECK(seen[i]==(i!=TAGGED));
        BOOL ok=GetOverlappedResult(h,&ov[i],&got,FALSE);
        if (i==READS-1) CHECK(!ok && GetLastError()==ERROR_HANDLE_EOF && !got);
        else CHECK(ok && got==sizeof(dst[i]) && !memcmp(dst[i],src+ov[i].Offset,got));
        CHECK(CloseHandle(events[i]));
    }
    depth(port,0);
    CHECK(CloseHandle(h));
}

/* One registered peer remains alive while the other drains. Then both
 * remove 64 from a queue of 128. Only per-consumer FIFO is deterministic. */
typedef struct { HANDLE port,ready,go; Batch b; } Peer;
static void wait1(HANDLE h) { CHECK(WaitForSingleObject(h,4000)==WAIT_OBJECT_0); }
static DWORD WINAPI compete(void *param)
{
    Peer *p=param;
    receive(p->port,FALSE,&p->b,64,0,FALSE,0,WAIT_TIMEOUT);
    CHECK(SetEvent(p->ready));
    wait1(p->go);
    receive(p->port,FALSE,&p->b,64,64,FALSE,0,0);
    CHECK(SetEvent(p->ready));
    wait1(p->go);
    Sleep(15);
    post(p->port,18,1,FALSE);
    return 0;
}

/* An output array can straddle a page, start at a page boundary, or
 * put half its first element on each page. Keep the surrounding bytes. */
static void boundaries(HANDLE port)
{
    BYTE *pages=VirtualAlloc(NULL, 3*4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    const unsigned offsets[]={0, 8, 24, 32, 40, 64, 15*32, 16*32, 17*32, 32*32};
    const unsigned sizes[]={1, 13, 15, 16, 17, 31, 32, 33, 63, 64, 129};
    LARGE_INTEGER zero={0};
    CHECK(pages);
    for (unsigned j=0;j<sizeof(offsets)/sizeof(*offsets);j++) {
        Packet *p=(Packet *)(pages+4096-offsets[j]);
        for (unsigned k=0;k<sizeof(sizes)/sizeof(*sizes);k++) {
            ULONG n=0, total=sizes[k];
            memset(pages,0x6c,3*4096);
            post(port,31,total,FALSE);
            CHECK(!NtRemoveIoCompletionEx(port,p,129,&n,&zero,FALSE) && n==total);
            for (ULONG i=0;i<n;i++) {
                unsigned id=31+i;
                CHECK(p[i].key==BASE+id && p[i].value==value(id,FALSE));
                CHECK(p[i].io.status==code(id) && p[i].information==information(id));
            }
            for (BYTE *b=pages;b<(BYTE *)p;b++) CHECK(*b==0x6c);
            for (BYTE *b=(BYTE *)(p+n);b<pages+3*4096;b++) CHECK(*b==0x6c);
            depth(port,0);
        }
    }
    CHECK(VirtualFree(pages,0,MEM_RELEASE));
}

static void contention(HANDLE port)
{
    Peer p={.port=port};
    Batch b;
    BYTE seen[128]={0};
    p.ready=CreateEventW(NULL,FALSE,FALSE,NULL);
    p.go=CreateEventW(NULL,FALSE,FALSE,NULL);
    CHECK(p.ready && p.go);
    HANDLE worker=CreateThread(NULL,0,compete,&p,0,NULL);
    CHECK(worker);
    wait1(p.ready);
    post(port,8,64,FALSE);
    receive(port,FALSE,&b,64,64,FALSE,0,0);
    verify(&b,64,8,FALSE);
    post(port,0,128,FALSE);
    CHECK(SetEvent(p.go));
    receive(port,FALSE,&b,64,64,FALSE,0,0);
    wait1(p.ready);
    for (unsigned side=0;side<2;side++) {
        const Packet *e=side?p.b.u.nt:b.u.nt;
        for (unsigned i=0;i<64;i++) {
            ULONG_PTR id=e[i].key-BASE;
            CHECK(id<128 && !seen[id] && (!i || e[i].key>e[i-1].key));
            CHECK(e[i].io.status==code((unsigned)id) && e[i].information==information((unsigned)id));
            CHECK(e[i].value==value((unsigned)id,FALSE));
            seen[id]=1;
        }
    }
    for (unsigned i=0;i<128;i++) CHECK(seen[i]);
    depth(port,0);
    CHECK(SetEvent(p.go)); /* Initially empty. A producer can beat the wait. */
    receive(port,FALSE,&b,64,1,FALSE,2000,0);
    verify(&b,1,18,FALSE);
    wait1(worker);
    CHECK(CloseHandle(worker) && CloseHandle(p.ready) && CloseHandle(p.go));
    depth(port,0);
}

int main(void)
{
    static const unsigned counts[]={1,4,15,16,32,64};
    LARGE_INTEGER f,delay={0};
    Batch b;
    ULONG n=0;
    CHECK(QueryPerformanceFrequency(&f) && f.QuadPart>0);
    hz=f.QuadPart;
    deadline=GetTickCount64()+30000;
    HANDLE port=new_port();
    CHECK((DWORD)NtRemoveIoCompletionEx(port,b.u.nt,0,&n,&delay,FALSE)==0xc000000du);
    for (int win=0;win<2;win++) {
        controls(port,win);
        real_file(port,win);
    }
    printf("control fifo=ok partial=ok timeout=ok apc=ok events=ok qpc=%lld\n",hz);
    for (unsigned c=0;c<6;c++) {
        for (int w=0;w<2;w++) {
            BOOL win=w^(c&1);
            measure(port,counts[c],win,TRUE);
            measure(port,counts[c],win,FALSE);
        }
    }
    fflush(stdout);
    boundaries(port);
    contention(port);
    receive(port,FALSE,&b,64,0,FALSE,0,WAIT_TIMEOUT);
    CHECK(CloseHandle(port) && GetTickCount64()<deadline);
    puts("PASS completion batches contention=ok");
    return 0;
}
