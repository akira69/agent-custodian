// A one-scan directory cursor. Only reveal sizes, skipped entries and hex
// directory names. TypeScript chooses whether to descend into each directory.
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>

#define CHECK(ok) do { if (!(ok)) exit(2); } while (0)
static int request(void) {
    CHECK(!fflush(stdout));
    int answer = getchar();
    CHECK(answer == 'Y' || answer == 'N');
    return answer == 'Y';
}

static int descend(const char *name) {
    putchar('D');
    while (*name) printf("%02x", (unsigned char)*name++);
    putchar('\n');
    return request();
}

#ifdef _WIN32
#include <windows.h>
#include <winternl.h>
#include <wchar.h>

// Windows diagnostics use numeric statuses only. 1000+ identifies a failed check.
#undef CHECK
#define CHECK(ok) do { if (!(ok)) ExitProcess(1000 + __LINE__); } while (0)

static FILE_ID_INFO identity(HANDLE h) {
    FILE_ID_INFO id;
    FILE_BASIC_INFO basic;
    CHECK(GetFileInformationByHandleEx(h, FileBasicInfo, &basic, sizeof basic));
    CHECK((basic.FileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY |
          FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_DEVICE)) == FILE_ATTRIBUTE_DIRECTORY);
    CHECK(GetFileInformationByHandleEx(h, FileIdInfo, &id, sizeof id));
    return id;
}

static HANDLE child(HANDLE parent, WCHAR *name, size_t length) {
    CHECK(length && length <= 255 && name[length-1] != '.' && name[length-1] != ' ');
    for (size_t i=0; i<length; i++) CHECK(name[i] && !wcschr(L"\\/:", name[i]));
    UNICODE_STRING text = {(USHORT)(length*2), (USHORT)(length*2), name};
    OBJECT_ATTRIBUTES attrs = {.Length=sizeof attrs,.RootDirectory=parent,.ObjectName=&text,.Attributes=0x1000}; // OBJ_DONT_REPARSE
    IO_STATUS_BLOCK status;
    HANDLE h;
    NTSTATUS result = NtOpenFile(&h, FILE_READ_ATTRIBUTES | FILE_LIST_DIRECTORY, &attrs, &status,
          FILE_SHARE_READ | FILE_SHARE_WRITE, FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT);
    if (result != 0) ExitProcess((DWORD)result);
    identity(h);
    return h;
}

static void visit(HANDLE h, int depth) {
    CHECK(depth <= 64);
    FILE_BASIC_INFO before, after;
    CHECK(GetFileInformationByHandleEx(h, FileBasicInfo, &before, sizeof before));
    const DWORD capacity = 65536;
    unsigned char *page = malloc(capacity);
    CHECK(page);
    while (GetFileInformationByHandleEx(h, FileIdExtdDirectoryInfo, page, capacity)) {
        DWORD offset = 0;
        for (;;) {
            FILE_ID_EXTD_DIR_INFO *e = (void *)(page + offset);
            CHECK(capacity-offset >= offsetof(FILE_ID_EXTD_DIR_INFO, FileName));
            DWORD len = e->FileNameLength;
            CHECK(len && !(len%2) && len <= 510 &&
                  len <= capacity-offset - offsetof(FILE_ID_EXTD_DIR_INFO, FileName));
            WCHAR *name = e->FileName;
            if ((len==2 && name[0]=='.') || (len==4 && name[0]=='.' && name[1]=='.')) {
                // Skip dot entries.
            } else if (e->ReparsePointTag || (e->FileAttributes & (FILE_ATTRIBUTE_DEVICE |
                       FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_OFFLINE)) ||
                       (len==8 && !_wcsnicmp(name,L".git",4))) {
                puts("S");
            } else if (e->FileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
                char utf8[1024];
                int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, name, len/2,
                                            utf8, sizeof utf8-1, NULL, NULL);
                CHECK(n>0);
                utf8[n]=0;
                if (descend(utf8)) {
                    HANDLE sub = child(h,name,len/2);
                    FILE_ID_INFO id = identity(sub);
                    CHECK(!memcmp(&id.FileId,&e->FileId,sizeof id.FileId));
                    visit(sub,depth+1);
                    CHECK(CloseHandle(sub));
                }
            } else {
                printf("F%lld\n",(long long)e->EndOfFile.QuadPart);
            }
            if (!e->NextEntryOffset) break;
            CHECK(e->NextEntryOffset < capacity-offset && !(e->NextEntryOffset%8));
            offset += e->NextEntryOffset;
        }
    }
    DWORD error=GetLastError();
    if (error!=ERROR_NO_MORE_FILES) ExitProcess(0x80070000 | (error & 0xffff));
    free(page);
    CHECK(GetFileInformationByHandleEx(h, FileBasicInfo, &after, sizeof after));
    if (before.ChangeTime.QuadPart!=after.ChangeTime.QuadPart ||
        before.LastWriteTime.QuadPart!=after.LastWriteTime.QuadPart) ExitProcess(21);
    puts("U");
}

static int select_root(const WCHAR *path, HANDLE *chain) {
    CHECK(wcslen(path)>3 && path[1]==':' && path[2]=='\\' && iswalpha(path[0]));
    WCHAR drive[]={path[0],':',0}, root[]={path[0],':','\\',0}, target[1024];
    const WCHAR prefix[]=L"\\Device\\HarddiskVolume";
    CHECK(QueryDosDeviceW(drive,target,1024) && !wcsncmp(target,prefix,wcslen(prefix)));
    WCHAR *number=target+wcslen(prefix);
    CHECK(*number && wcsspn(number,L"0123456789")==wcslen(number) && GetDriveTypeW(root)==DRIVE_FIXED);
    chain[0]=CreateFileW(root,FILE_READ_ATTRIBUTES,7,NULL,OPEN_EXISTING,
                         FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,NULL);
    identity(chain[0]);
    WCHAR *part=(WCHAR *)path+3;
    int n=0;
    for (;;) {
        size_t size=wcscspn(part,L"\\");
        CHECK(n<100 && !(size==4 && !_wcsnicmp(part,L".git",4)));
        chain[n+1]=child(chain[n],part,size);
        n++;
        if (!part[size]) return n;
        part+=size+1;
    }
}

int wmain(int argc,WCHAR **argv) {
    CHECK(argc==2);
    HANDLE first[101], second[101];
    int n=select_root(argv[1],first);
    puts("R");
    CHECK(request());
    visit(first[n],0);
    CHECK(select_root(argv[1],second)==n);
    for(int i=0;i<=n;i++) {
        FILE_ID_INFO a=identity(first[i]), b=identity(second[i]);
        CHECK(!memcmp(&a,&b,sizeof a));
        CloseHandle(first[i]);
        CloseHandle(second[i]);
    }
    puts("E");
    return 0;
}
#else
#include "posix.h"
#endif
