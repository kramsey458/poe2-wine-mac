/* Standalone Wine handoff probe. No game, desktop, or other process is needed. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define PAIRS 4
#define ROUNDS 1200
#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "line %d failed: %s\n", __LINE__, #expr); ExitProcess(1); } } while (0)

typedef struct {
    HANDLE start[2], done[2];
    volatile LONG received;
} Channel;

static DWORD WINAPI respond(void *data)
{
    Channel *ch = data;
    for (int i = 0; i < ROUNDS; ++i) {
        DWORD expected = i & 1;
        CHECK(WaitForMultipleObjectsEx(2, ch->start, FALSE, 3000, i % 3 == 0) == expected);
        InterlockedIncrement(&ch->received);
        CHECK(SetEvent(ch->done[expected]));
    }
    return 0;
}

static DWORD WINAPI request(void *data)
{
    Channel *ch = data;
    for (int i = 0; i < ROUNDS; ++i) {
        DWORD which = i & 1;
        CHECK(SetEvent(ch->start[which]));
        CHECK(WaitForMultipleObjectsEx(2, ch->done, FALSE, 3000, i % 3 == 1) == which);
        CHECK(ch->received == i + 1);
        CHECK(WaitForMultipleObjects(2, ch->done, FALSE, 0) == WAIT_TIMEOUT);
    }
    return 0;
}

static VOID CALLBACK alert(ULONG_PTR data)
{
    InterlockedIncrement((LONG *)data);
}

static DWORD WINAPI leave_mutex(void *data)
{
    HANDLE mutex = data;
    CHECK(WaitForSingleObjectEx(mutex, 1000, TRUE) == WAIT_OBJECT_0);
    return 0; /* Exit after an alertable wait while still owning the mutex. */
}

static void test_abandoned(void)
{
    HANDLE pair[2], worker;
    CHECK((pair[0] = CreateMutexW(NULL, TRUE, NULL)));
    CHECK((pair[1] = CreateMutexW(NULL, FALSE, NULL)));
    CHECK((worker = CreateThread(NULL, 0, leave_mutex, pair[1], 0, NULL)));
    CHECK(WaitForSingleObject(worker, 3000) == WAIT_OBJECT_0);
    CloseHandle(worker);
    CHECK(WaitForMultipleObjectsEx(2, pair, TRUE, 1000, TRUE) == WAIT_ABANDONED_0);
    CHECK(ReleaseMutex(pair[1]));
    CHECK(ReleaseMutex(pair[0]) && ReleaseMutex(pair[0]));
    CHECK(WaitForMultipleObjectsEx(2, pair, TRUE, 0, TRUE) == WAIT_OBJECT_0);
    CHECK(ReleaseMutex(pair[0]) && ReleaseMutex(pair[1]));
    CloseHandle(pair[0]);
    CloseHandle(pair[1]);
}

int main(void)
{
    Channel channels[PAIRS] = {0};
    HANDLE workers[PAIRS * 2], both[2], mutex;
    LONG apcs = 0;
    for (int i = 0; i < 16; ++i) test_abandoned();
    for (int j = 0; j < 2; ++j) CHECK((both[j] = CreateEventW(NULL, FALSE, FALSE, NULL)));
    for (int i = 0; i < 16; ++i) {
        CHECK(WaitForMultipleObjects(2, both, FALSE, 1) == WAIT_TIMEOUT);
        CHECK(SetEvent(both[1]));
        CHECK(WaitForMultipleObjects(2, both, TRUE, 0) == WAIT_TIMEOUT);
        CHECK(SetEvent(both[0]));
        CHECK(WaitForMultipleObjects(2, both, TRUE, 1000) == WAIT_OBJECT_0);
        CHECK(WaitForMultipleObjects(2, both, FALSE, 0) == WAIT_TIMEOUT);
        CHECK(QueueUserAPC(alert, GetCurrentThread(), (ULONG_PTR)&apcs));
        CHECK(WaitForMultipleObjectsEx(2, both, FALSE, 1000, TRUE) == WAIT_IO_COMPLETION);
        CHECK(apcs == i + 1);
    }
    CHECK((mutex = CreateMutexW(NULL, TRUE, NULL)));
    CHECK(WaitForSingleObject(mutex, 0) == WAIT_OBJECT_0);
    CHECK(ReleaseMutex(mutex) && ReleaseMutex(mutex));
    CloseHandle(mutex);
    for (int j = 0; j < 2; ++j) CloseHandle(both[j]);

    for (int i = 0; i < PAIRS; ++i) {
        for (int j = 0; j < 2; ++j) {
            CHECK((channels[i].start[j] = CreateEventW(NULL, FALSE, FALSE, NULL)));
            CHECK((channels[i].done[j] = CreateEventW(NULL, FALSE, FALSE, NULL)));
        }
        CHECK((workers[2 * i] = CreateThread(NULL, 0, respond, &channels[i], 0, NULL)));
        CHECK((workers[2 * i + 1] = CreateThread(NULL, 0, request, &channels[i], 0, NULL)));
    }
    CHECK(WaitForMultipleObjects(PAIRS * 2, workers, TRUE, 12000) == WAIT_OBJECT_0);
    for (int i = 0; i < PAIRS; ++i) {
        CHECK(channels[i].received == ROUNDS);
        for (int j = 0; j < 2; ++j) {
            CloseHandle(channels[i].start[j]);
            CloseHandle(channels[i].done[j]);
            CloseHandle(workers[2 * i + j]);
        }
    }
    printf("%d request/reply pairs, %ld APCs, 16 mutex abandonments, wait-all and deadlines passed\n", PAIRS * ROUNDS, apcs);
    return 0;
}
