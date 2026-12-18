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


#define WEB_PORT  9315
#define PBUF      1024

static char g_root[PBUF] = "";       /* solo test su PC: radice finta */

#include "tile.h"
#define TITLE_ID TILE_TITLE_ID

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

  int rc = tile_write_files(WEB_PORT);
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
