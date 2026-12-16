/* Synthetic Windows executable: no network, no vendor code, no real key. */
#include <windows.h>
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    const char *repo = NULL, *keys = NULL, *zones = NULL;
    int download = 0, version = 0;
    for (int i=1;i<argc;i++) {
        if (!strcmp(argv[i], "-r") && i+1<argc) repo=argv[++i];
        else if (!strncmp(argv[i], "--key-dir=", 10)) keys=argv[i]+10;
        else if (!strncmp(argv[i], "--zones=", 8)) zones=argv[i]+8;
        else if (!strcmp(argv[i], "-c") && i+1<argc) download=!strcmp(argv[++i],"download");
        else if (!strcmp(argv[i], "-s") && i+1<argc) version=!strcmp(argv[++i],"90");
    }
    if (!repo || !keys || !zones || !download || !version) return 4;
    char path[4096], buf[128]={0};
    FILE *f=fopen(zones,"rb"); if (!f) return 11; fclose(f);
    if (snprintf(path,sizeof(path),"%s\\agent.key",keys)>=sizeof(path)) return 4;
    f=fopen(path,"rb"); if (!f) return 13;
    fread(buf,1,sizeof(buf)-1,f); fclose(f);
    if (snprintf(path,sizeof(path),"%s\\fixture.vdb",repo)>=sizeof(path)) return 4;
    f=fopen(path,"wb"); if (!f) return 4;
    fputs(buf,f); fclose(f);
    if (!strcmp(buf,"fixture-fail")) return 9;
    if (!strcmp(buf,"fixture-block")) return 12;
    if (!strcmp(buf,"fixture-nochange")) return 8;
    return 0;
}
