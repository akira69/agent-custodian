#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <dirent.h>
#include <errno.h>
#include <strings.h>
#ifdef __APPLE__
#include <sys/mount.h>
#define MTIME st_mtimespec
#define CTIME st_ctimespec
#else
#include <sys/vfs.h>
#define MTIME st_mtim
#define CTIME st_ctim
#endif

static int same(struct stat a,struct stat b) {
    return a.st_dev==b.st_dev && a.st_ino==b.st_ino;
}

static int directory(int parent,const char *name) {
    int fd=openat(parent,name,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    struct statfs fs;
    CHECK(fd>=0 && fstatfs(fd,&fs)==0);
#ifdef __APPLE__
    CHECK(fs.f_flags & MNT_LOCAL);
#else
    // Conservative local filesystem allowlist for this preview.
    switch ((unsigned long)fs.f_type) {
        case 0xef53: case 0x01021994: case 0x794c7630: case 0x9123683e:
        case 0x58465342: case 0x2fc12fc1: break;
        default: exit(2);
    }
#endif
    return fd;
}

static void visit(int fd,int depth) {
    CHECK(depth<=64);
    struct stat before,after;
    CHECK(!fstat(fd,&before));
    DIR *dir=fdopendir(fd);
    CHECK(dir);
    for (;;) {
        errno=0;
        struct dirent *e=readdir(dir);
        if (!e) { CHECK(!errno); break; }
        const char *name=e->d_name;
        if (!strcmp(name,".") || !strcmp(name,"..")) continue;
        if (!strcasecmp(name,".git")) { puts("S"); continue; }
        struct stat entry;
        CHECK(!fstatat(fd,name,&entry,AT_SYMLINK_NOFOLLOW));
        if (entry.st_dev!=before.st_dev) puts("S");
        else if (S_ISREG(entry.st_mode)) printf("F%lld\n",(long long)entry.st_size);
        else if (S_ISDIR(entry.st_mode)) {
            if (descend(name)) {
                int sub=directory(fd,name);
                struct stat current;
                CHECK(!fstat(sub,&current) && same(entry,current));
                visit(sub,depth+1);
            }
        } else puts("S");
    }
    CHECK(!fstat(fd,&after) && before.MTIME.tv_sec==after.MTIME.tv_sec &&
          before.MTIME.tv_nsec==after.MTIME.tv_nsec && before.CTIME.tv_sec==after.CTIME.tv_sec &&
          before.CTIME.tv_nsec==after.CTIME.tv_nsec);
    CHECK(!closedir(dir));
    puts("U");
}

static int selected(const char *path,struct stat *chain,int verify) {
    CHECK(path[0]=='/' && path[1] && strlen(path)<=4095);
    char *copy=strdup(path+1), *part=copy;
    CHECK(copy);
    int fd=directory(AT_FDCWD,"/");
    for(int i=0;;i++) {
        char *end=strchr(part,'/');
        if (end) *end=0;
        CHECK(i<100 && *part && strcmp(part,".") && strcmp(part,"..") && strcasecmp(part,".git"));
        int sub=directory(fd,part);
        CHECK(!close(fd));
        fd=sub;
        struct stat current;
        CHECK(!fstat(fd,&current));
        if (verify) CHECK(same(chain[i],current));
        else chain[i]=current;
        if (!end) break;
        part=end+1;
    }
    free(copy);
    return fd;
}

int main(int argc,char **argv) {
    CHECK(argc==2);
    struct stat chain[100];
    int root=selected(argv[1],chain,0);
    puts("R");
    CHECK(request());
    visit(root,0);
    CHECK(!close(selected(argv[1],chain,1)));
    puts("E");
    return 0;
}
