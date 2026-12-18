/*
 * ps5space-icona.elf: aggiunge l'icona "PS5 Space Explorer" in Contenuti
 * multimediali. Va lanciato una volta sola (e di nuovo solo se l'icona sparisce).
 *
 * L'icona è un collegamento web, come quelli di BFpilot e del Payload manager:
 * /user/app/SPEX00001/sce_sys con param.json (applicationCategoryType 65536,
 * deeplinkUri http://127.0.0.1:9315/) e icon0.png, registrato con
 * sceAppInstUtilAppInstallTitleDir come nel campione install_app dell'SDK
 * (stesse librerie). Apre la pagina servita da ps5space-agent.elf: se l'agente
 * non è attivo, la pagina non si apre.
 *
 * È separato dall'agente apposta: le librerie di installazione si caricano solo
 * qui, così un problema con esse non può impedire all'agente di partire.
 * Appena avviato rilascia la pipe kernel dell'SDK (come l'agente, vedi
 * agent.c): da lì in poi può essere fermato in qualsiasi momento senza rischi.
 *
 * Test su PC: cc -DICON_HOST -o icona-host icona.c && ./icona-host --root DIR
 */

#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#ifndef ICON_HOST
#  include <netinet/in.h>
#  include <sys/socket.h>
#  include <sys/syscall.h>
#  include <ps5/payload.h>
#endif

#include "icon.h"

#define TITLE_ID  "SPEX00001"
#define WEB_PORT  9315
#define PBUF      1024

static char g_root[PBUF] = "";       /* solo test su PC: radice finta */

#ifndef ICON_HOST
typedef struct notify_request {
  char useless1[45];
  char message[3075];
} notify_request_t;

int sceKernelSendNotificationRequest(int, notify_request_t*, size_t, int);
int sceAppInstUtilInitialize(void);
int sceAppInstUtilAppInstallTitleDir(const char*, const char*, void*);
#endif

static void
notify(const char *fmt, ...) {
  char msg[512];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(msg, sizeof msg, fmt, ap);
  va_end(ap);
#ifdef ICON_HOST
  printf("%s\n", msg);
#else
  notify_request_t req;
  memset(&req, 0, sizeof req);
  snprintf(req.message, sizeof req.message, "%s", msg);
  sceKernelSendNotificationRequest(0, &req, sizeof req, 0);
#endif
}

#ifndef ICON_HOST
/* Stesso rilascio della pipe kernel dell'agente (agent.c, release_kernel_pipe). */
#define PS5_IPV6_PKTINFO 46
static int
release_kernel_pipe(void) {
  payload_args_t *args = payload_get_args();
  if(!args || !args->rwpair) return -1;
  int master = args->rwpair[0], victim = args->rwpair[1];
  uint64_t kpipe = (uint64_t)args->kpipe_addr;
  if(master < 0 || victim < 0 || (kpipe & 7) || (kpipe >> 48) != 0xffff) return -1;
  uint32_t aim[5] = {0, 0, 0, 0, 0};
  uint32_t empty[5] = {0, 0, 0x4000, 0, 0};
  uint64_t target = kpipe + 4;
  memcpy(aim, &target, sizeof target);
  if(setsockopt(master, IPPROTO_IPV6, PS5_IPV6_PKTINFO, aim, sizeof aim)) return -1;
  if(setsockopt(victim, IPPROTO_IPV6, PS5_IPV6_PKTINFO, empty, sizeof empty)) return -1;
  return 0;
}
#endif

static int
write_whole(const char *path, const void *data, size_t len) {
  char tmp[PBUF + 8];
  snprintf(tmp, sizeof tmp, "%s.tmp", path);
  unlink(tmp);
  int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL, 0644);
  if(fd < 0) return -errno;
  size_t off = 0;
  int rc = 0;
  while(off < len) {
    ssize_t n = write(fd, (const char*)data + off, len - off);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) {
      rc = n < 0 ? -errno : -EIO;
      break;
    }
    off += (size_t)n;
  }
  if(close(fd) && !rc) rc = -errno;
  if(!rc && rename(tmp, path)) rc = -errno;
  if(rc) unlink(tmp);
  return rc;
}

static int
mkdir_ok(const char *path) {
  if(!mkdir(path, 0755)) return 0;
  int err = errno;
  struct stat st;
  if(err == EEXIST && !lstat(path, &st) && S_ISDIR(st.st_mode)) return 0;
  return err ? -err : -ENOTDIR;
}

/* cartella dell'icona; 0 o errno negativo */
static int
write_files(void) {
  char app[PBUF], dir[PBUF], sys[PBUF], param[PBUF], icon[PBUF];
  char json[512];
  int jl = snprintf(json, sizeof json,
                    "{\n"
                    "  \"applicationCategoryType\": 65536,\n"
                    "  \"titleId\": \"" TITLE_ID "\",\n"
                    "  \"deeplinkUri\": \"http://127.0.0.1:%d/\",\n"
                    "  \"localizedParameters\": {\n"
                    "    \"defaultLanguage\": \"en-US\",\n"
                    "    \"en-US\": {\n"
                    "      \"titleName\": \"PS5 Space Explorer\"\n"
                    "    }\n"
                    "  }\n"
                    "}\n", WEB_PORT);
  if(jl <= 0 || jl >= (int)sizeof json) return -EINVAL;
  snprintf(app, sizeof app, "%s/user/app", g_root);
  snprintf(dir, sizeof dir, "%s/" TITLE_ID, app);
  snprintf(sys, sizeof sys, "%s/sce_sys", dir);
  snprintf(param, sizeof param, "%s/param.json", sys);
  snprintf(icon, sizeof icon, "%s/icon0.png", sys);
  int rc = mkdir_ok(app);
  if(!rc) rc = mkdir_ok(dir);
  if(!rc) rc = mkdir_ok(sys);
  if(!rc) rc = write_whole(param, json, (size_t)jl);
  if(!rc) rc = write_whole(icon, TILE_ICON0, TILE_ICON0_LEN);
  return rc;
}

int
main(int argc, char *argv[]) {
  for(int i = 1; i < argc; i++) {
    if(!strcmp(argv[i], "--root") && i + 1 < argc) snprintf(g_root, sizeof g_root, "%s", argv[++i]);
  }
#ifndef ICON_HOST
  syscall(SYS_thr_set_name, -1, "ps5space-icona.elf");
  if(release_kernel_pipe() && release_kernel_pipe())
    notify("PS5 Space Explorer: attenzione, pipe kernel non rilasciata dall'installatore dell'icona.");
#endif

  int rc = write_files();
  if(rc) {
    notify("PS5 Space Explorer: icona non creata, impossibile scrivere in /user/app (errore %d).", -rc);
    return 1;
  }
#ifndef ICON_HOST
  notify("PS5 Space Explorer: registrazione dell'icona in corso...");
  if((rc = sceAppInstUtilInitialize())) {
    notify("PS5 Space Explorer: icona non registrata (sceAppInstUtilInitialize 0x%08x).", (unsigned)rc);
    return 1;
  }
  if((rc = sceAppInstUtilAppInstallTitleDir(TITLE_ID, "/user/app/", NULL))) {
    notify("PS5 Space Explorer: icona non registrata (AppInstallTitleDir 0x%08x).", (unsigned)rc);
    return 1;
  }
#endif
  notify("PS5 Space Explorer: icona aggiunta in Contenuti multimediali. "
         "Si apre quando ps5space-agent.elf è attivo.");
  return 0;
}
