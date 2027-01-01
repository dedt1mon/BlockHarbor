/*
 * The theme is needed before the language dialog. Keep this query independent
 * from the install / remove worker and restrict it to one numeric result.
 * Windows' system SQLite is optional; failure always means calendar mode.
 */
typedef struct sqlite3 sqlite3;
typedef int (*SeasonRow)(void *, int, char **, char **);
typedef int (*SeasonOpen)(const char *, sqlite3 **, int, const char *);
typedef int (*SeasonExec)(sqlite3 *, const char *, SeasonRow, void *, char **);
typedef void (*SeasonProgress)(sqlite3 *, int, int (*)(void *), void *);
typedef int (*SeasonClose)(sqlite3 *);
typedef struct {
    SeasonOpen open;
    SeasonExec exec;
    SeasonProgress progress;
    SeasonClose close;
} SeasonDb;

static int seasonRow(void *out, int columns, char **fields, char **names) {
    (void)names;
    if (columns == 1 && fields[0] && fields[0][0] == '2'
        && fields[0][1] >= '1' && fields[0][1] <= '4' && !fields[0][2])
        *(int *)out = 20 + fields[0][1] - '0';
    return 0;
}

static int seasonBudget(void *remaining) {
    return --*(int *)remaining <= 0;
}

static int readSeason(SeasonDb sql, const char *path) {
    // SQLITE_OPEN_READONLY | SQLITE_OPEN_PRIVATECACHE | SQLITE_OPEN_NOFOLLOW.
    // No URI handling, create flag, extension loading or busy wait.
    const int flags = 0x00000001 | 0x00040000 | 0x01000000;
    sqlite3 *db = NULL;
    int preference = 0, remaining = 20;
    if (sql.open(path, &db, flags, NULL) == 0) {
        sql.progress(db, 1000, seasonBudget, &remaining);
        int rc = sql.exec(db,
            "PRAGMA trusted_schema = OFF; PRAGMA query_only = ON;"
            "SELECT CASE value WHEN 'winter' THEN 21 WHEN 'spring' THEN 22 "
            "WHEN 'summer' THEN 23 WHEN 'autumn' THEN 24 ELSE 0 END "
            "FROM main.settings WHERE key='uiSeason' LIMIT 1",
            seasonRow, &preference, NULL);
        if (rc) preference = 0;
    }
    if (db) sql.close(db);
    return preference;
}

#ifdef _WIN32
#include <shlobj.h>

static BOOL seasonDatabase(WCHAR *path, size_t capacity, LPCWSTR root) {
    static const WCHAR relative[] = L"\\BlockHarbor-4\\settings.sqlite3";
    static const WCHAR *const suffixes[] = {L"", L"-journal", L"-shm", L"-wal"};
    size_t n = lstrlenW(root);
    if (n < 3 || root[1] != L':' || root[2] != L'\\' ||
        n + ARRAYSIZE(relative) + ARRAYSIZE(L"-journal") > capacity) return FALSE;
    CopyMemory(path, root, n * sizeof(WCHAR));
    CopyMemory(path + n, relative, sizeof(relative));
    n += ARRAYSIZE(relative) - 1;
    // Refuse redirected paths before opening the database or any sidecar.
    // Only the ordinary, local BlockHarbor data directory is eligible.
    for (size_t i = 3; i < n; ++i) {
        if (path[i] != L'\\') continue;
        path[i] = 0;
        DWORD attr = GetFileAttributesW(path);
        path[i] = L'\\';
        if (attr == INVALID_FILE_ATTRIBUTES || !(attr & FILE_ATTRIBUTE_DIRECTORY)
            || (attr & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_OFFLINE))) return FALSE;
    }
    for (size_t i = 0; i < ARRAYSIZE(suffixes); ++i) {
        CopyMemory(path + n, suffixes[i], (size_t)(lstrlenW(suffixes[i]) + 1) * sizeof(WCHAR));
        DWORD attr = GetFileAttributesW(path);
        if (attr == INVALID_FILE_ATTRIBUTES) {
            if (!i || GetLastError() != ERROR_FILE_NOT_FOUND) return FALSE;
        } else if (attr & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT
                          | FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_DEVICE)) return FALSE;
    }
    path[n] = 0;
    return TRUE;
}

static int wizardSeason(void) {
    WCHAR path[1024], *root = NULL;
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_LocalAppData, KF_FLAG_DONT_VERIFY, NULL, &root)) || !root)
        return 0;
    BOOL exists = seasonDatabase(path, ARRAYSIZE(path), root);
    CoTaskMemFree(root);
    char utf8[4096];
    if (!exists || !WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, -1,
                                        utf8, sizeof(utf8), NULL, NULL)) return 0;
    HMODULE library = LoadLibraryExW(L"winsqlite3.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!library) return 0;
    // Fixed Windows x64 SQLite ABI. Load only from System32, never the setup
    // directory. All handles are closed before releasing the module.
    SeasonDb sql;
#define BH_DB(field, name) do { \
    FARPROC f = GetProcAddress(library, name); \
    _Static_assert(sizeof(f) == sizeof(sql.field), "Expected native function pointer"); \
    CopyMemory(&sql.field, &f, sizeof(f)); \
} while (0)
    BH_DB(open, "sqlite3_open_v2");
    BH_DB(exec, "sqlite3_exec");
    BH_DB(progress, "sqlite3_progress_handler");
    BH_DB(close, "sqlite3_close");
#undef BH_DB
    int choice = sql.open && sql.exec && sql.progress && sql.close ? readSeason(sql, utf8) : 0;
    FreeLibrary(library);
    return choice;
}
#endif
