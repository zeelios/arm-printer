/*
 * win_stub.c - the front of arm-printer-windows-arm64.exe. tools/build_win_arm64.py appends Python, Pillow and the
 * arm-printer scripts to it; this unpacks them once, then runs them with the same arguments, console and exit code.
 *
 * File layout: this exe | entries | trailer
 *   entry:   uint32 path length, UTF-8 path, uint32 data length, data; a path length of 0 ends the list
 *   trailer: 32 bytes, struct trailer below (all numbers little-endian, as on every Windows)
 *
 * Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#define PATH_CAP 1024
#define CMD_CAP 32768 /* the longest command line Windows takes */

struct trailer {
    char magic[8];
    uint64_t offset, size, hash;
};

static int fail(const wchar_t *what) {
    DWORD err = GetLastError();
    fwprintf(stderr, L"arm-printer: %ls (Windows error %lu)\n", what, err);
    return 1;
}

static BOOL error(DWORD code) {
    SetLastError(code);
    return FALSE;
}

/* swprintf that fails instead of cutting the text short */
static BOOL fmt(wchar_t *out, size_t cap, const wchar_t *f, ...) {
    va_list ap;
    va_start(ap, f);
    int n = vswprintf(out, cap, f, ap);
    va_end(ap);
    return n >= 0 && (size_t)n < cap ? TRUE : error(ERROR_FILENAME_EXCED_RANGE);
}

static BOOL exists(const wchar_t *path) {
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

/* Errors are ignored here: a real one shows up when the caller creates path itself. */
static void make_parents(wchar_t *path) {
    for (wchar_t *p = path; (p = wcschr(p, L'\\')); p++) {
        *p = 0;
        CreateDirectoryW(path, NULL);
        *p = L'\\';
    }
}

static void remove_tree(const wchar_t *dir) {
    wchar_t path[PATH_CAP];
    WIN32_FIND_DATAW fd;
    if (!fmt(path, PATH_CAP, L"%ls\\*", dir)) return;
    HANDLE h = FindFirstFileW(path, &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (!wcscmp(fd.cFileName, L".") || !wcscmp(fd.cFileName, L"..")) continue;
            if (!fmt(path, PATH_CAP, L"%ls\\%ls", dir, fd.cFileName)) continue;
            if (!(fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) DeleteFileW(path);
            else if (fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) RemoveDirectoryW(path); /* the link only */
            else remove_tree(path);
        } while (FindNextFileW(h, &fd));
        FindClose(h);
    }
    RemoveDirectoryW(dir);
}

static BOOL write_file(const wchar_t *path, const void *data, uint32_t size) {
    DWORD done = 0;
    HANDLE h = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return FALSE;
    BOOL ok = WriteFile(h, data, size, &done, NULL);
    DWORD err = ok ? ERROR_DISK_FULL : GetLastError();
    CloseHandle(h);
    return ok && done == size ? TRUE : error(err);
}

static BOOL take_u32(const uint8_t **p, const uint8_t *end, uint32_t *v) {
    if (end - *p < 4) return error(ERROR_INVALID_DATA);
    memcpy(v, *p, 4);
    *p += 4;
    return TRUE;
}

static BOOL extract(const uint8_t *p, const uint8_t *end, const wchar_t *dir) {
    wchar_t name[PATH_CAP], path[PATH_CAP];
    uint32_t len, size;
    while (take_u32(&p, end, &len)) {
        if (!len) return TRUE;
        if (len >= PATH_CAP || len > (size_t)(end - p)) return error(ERROR_INVALID_DATA);
        int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, (const char *)p, (int)len, name, PATH_CAP - 1);
        if (!n) return FALSE;
        name[n] = 0;
        p += len;
        for (wchar_t *c = name; *c; c++)
            if (*c == L'/') *c = L'\\';
        if (!take_u32(&p, end, &size)) return FALSE;
        if (size > (size_t)(end - p)) return error(ERROR_INVALID_DATA);
        if (!fmt(path, PATH_CAP, L"%ls\\%ls", dir, name)) return FALSE;
        make_parents(path);
        if (!write_file(path, p, size)) return FALSE;
        p += size;
    }
    return FALSE;
}

/* Renames the finished tmp to rt. Retries for 5 s: a virus scanner reading the new files blocks the rename. */
static BOOL publish(const wchar_t *tmp, const wchar_t *rt, const wchar_t *ready) {
    DWORD err = 0;
    for (int i = 0; i < 25; i++) {
        if (MoveFileW(tmp, rt)) return TRUE;
        err = GetLastError();
        BOOL there = exists(rt); /* before looking for .ready: another process's folder appears with .ready inside */
        if (exists(ready)) return TRUE;
        if (there) remove_tree(rt); /* no .ready: a damaged leftover */
        Sleep(200);
    }
    return error(err);
}

/* Finds the unpacked files, or unpacks them in the first place that can be written. Puts the folder in rt. */
static BOOL prepare(const uint8_t *payload, const struct trailer *t, wchar_t *rt) {
    /* Program Files first: only administrators can change what the SYSTEM task runs from there. */
    static const wchar_t *const places[][2] = {{L"ProgramFiles", L"arm-printer\\rt-"},
                                               {L"LOCALAPPDATA", L"arm-printer\\rt-"},
                                               {L"TEMP", L"arm-printer-rt-"}};
    wchar_t base[PATH_CAP], tmp[PATH_CAP], ready[PATH_CAP], tmp_ready[PATH_CAP];
    DWORD err = ERROR_PATH_NOT_FOUND;
    for (size_t i = 0; i < sizeof places / sizeof *places; i++) {
        DWORD n = GetEnvironmentVariableW(places[i][0], base, PATH_CAP);
        if (!n || n >= PATH_CAP) continue;
        if (!fmt(rt, PATH_CAP, L"%ls\\%ls%016llx", base, places[i][1], (unsigned long long)t->hash) ||
            !fmt(ready, PATH_CAP, L"%ls\\.ready", rt) ||
            !fmt(tmp, PATH_CAP, L"%ls.tmp-%lu", rt, GetCurrentProcessId()) ||
            !fmt(tmp_ready, PATH_CAP, L"%ls\\.ready", tmp)) continue;
        if (exists(ready)) return TRUE;
        make_parents(tmp);
        BOOL ok = (CreateDirectoryW(tmp, NULL) || GetLastError() == ERROR_ALREADY_EXISTS) &&
                  extract(payload, payload + t->size, tmp) && write_file(tmp_ready, "", 0) && publish(tmp, rt, ready);
        if (!ok) err = GetLastError();
        remove_tree(tmp); /* gone already, unless something failed or another process was first */
        if (ok) return TRUE;
    }
    return error(err);
}

/* The command line after argv[0], untouched. Quotes only toggle in argv[0]; backslashes are ordinary there. */
static const wchar_t *skip_argv0(const wchar_t *p) {
    BOOL quoted = FALSE;
    for (; *p && (quoted || (*p != L' ' && *p != L'\t')); p++)
        if (*p == L'"') quoted = !quoted;
    while (*p == L' ' || *p == L'\t') p++;
    return p;
}

/* Python gets Ctrl+C too and ends the job properly; wait for it. */
static BOOL WINAPI on_ctrl(DWORD type) {
    return type == CTRL_C_EVENT || type == CTRL_BREAK_EVENT;
}

static HANDLE std_handle(DWORD which) {
    HANDLE h = GetStdHandle(which);
    SetHandleInformation(h, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
    return h;
}

int wmain(void) {
    static wchar_t exe[CMD_CAP], cmd[CMD_CAP];
    wchar_t rt[PATH_CAP], python[PATH_CAP];
    struct trailer t;

    DWORD n = GetModuleFileNameW(NULL, exe, CMD_CAP);
    if (!n || n >= CMD_CAP) return fail(L"cannot find its own file name");
    HANDLE file = CreateFileW(exe, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    LARGE_INTEGER total;
    if (file == INVALID_HANDLE_VALUE || !GetFileSizeEx(file, &total)) return fail(L"cannot read its own file");
    HANDLE map = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
    const uint8_t *view = map ? MapViewOfFile(map, FILE_MAP_READ, 0, 0, 0) : NULL;
    if (!view) return fail(L"cannot read its own file");

    uint64_t body = (uint64_t)total.QuadPart - sizeof t; /* never negative: the stub alone is bigger than a trailer */
    memcpy(&t, view + body, sizeof t);
    if (memcmp(t.magic, "ARMPBND1", 8) || t.offset > body || t.size != body - t.offset) {
        SetLastError(ERROR_INVALID_DATA);
        return fail(L"this file is damaged or incomplete, download it again");
    }
    if (!prepare(view + t.offset, &t, rt)) return fail(L"cannot unpack its files");
    UnmapViewOfFile(view);
    CloseHandle(map);
    CloseHandle(file);

    const wchar_t *args = skip_argv0(GetCommandLineW());
    if (!fmt(python, PATH_CAP, L"%ls\\python.exe", rt) ||
        !fmt(cmd, CMD_CAP, L"\"%ls\" -s \"%ls\\app\\armprinter.py\"%ls%ls", python, rt, *args ? L" " : L"", args))
        return fail(L"the command line is too long");
    if (!SetEnvironmentVariableW(L"ARM_PRINTER_EXE", exe) || !SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1") ||
        !SetEnvironmentVariableW(L"PYTHONUTF8", L"1")) return fail(L"cannot set the environment");

    /* Python dies with this process, but what Python starts does not: the administrator window has to outlive us. */
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
    HANDLE job = CreateJobObjectW(NULL, NULL);
    if (job) SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof limits);

    STARTUPINFOW si = {.cb = sizeof si, .dwFlags = STARTF_USESTDHANDLES, .hStdInput = std_handle(STD_INPUT_HANDLE),
                       .hStdOutput = std_handle(STD_OUTPUT_HANDLE), .hStdError = std_handle(STD_ERROR_HANDLE)};
    PROCESS_INFORMATION pi;
    SetConsoleCtrlHandler(on_ctrl, TRUE);
    if (!CreateProcessW(python, cmd, NULL, NULL, TRUE, CREATE_SUSPENDED, NULL, NULL, &si, &pi))
        return fail(L"cannot start Python");
    if (job) AssignProcessToJobObject(job, pi.hProcess); /* may fail inside another job: only the cleanup is lost */
    if (ResumeThread(pi.hThread) == (DWORD)-1) {
        fail(L"cannot start Python");
        TerminateProcess(pi.hProcess, 1);
        return 1;
    }
    DWORD code = 1;
    WaitForSingleObject(pi.hProcess, INFINITE);
    if (!GetExitCodeProcess(pi.hProcess, &code)) fail(L"cannot read the exit code");
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (job) CloseHandle(job);
    return (int)code;
}
