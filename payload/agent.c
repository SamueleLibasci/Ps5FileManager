/*
 * PS5 Space Explorer — agente per la PS5.
 *
 * Payload da inviare al caricatore ELF della console (porta 9021, lo stesso
 * usato da ps5upload). Resta in ascolto sulla porta 9314 e risponde ai
 * comandi dell'app sul PC: elenco cartelle, scansione completa (molto più
 * veloce che via FTP, perché fatta sulla console), spazio libero dei dischi,
 * lettura di piccoli file, elimina / rinomina / sposta.
 *
 * Lo stesso sorgente si compila anche su Linux (AGENT_HOST) per i test: in
 * quel caso l'opzione --root DIR fa da radice finta della PS5.
 *
 * Protocollo (testo, UTF-8):
 *   connessione      -> "PS5SPACE\t<proto>\t<versione>\n"
 *   richiesta        -> "COMANDO\targ1\targ2...\n"
 *                       (nei campi: \\ = backslash, \t = tab, \n = a capo)
 *   risposta ok      -> "OK\n" + righe di dati + ".\n"
 *   risposta errore  -> "ERR\t<errno>\t<messaggio>\n"
 *   READ             -> "OK\t<byte>\n" + contenuto grezzo
 */

#ifdef __linux__
#  define AGENT_HOST 1
#  define _GNU_SOURCE
#endif

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifdef AGENT_HOST
#  include <sys/statvfs.h>
#else
#  include <sys/mount.h>
#  include <sys/param.h>
#  include <sys/syscall.h>
#  include <sys/sysctl.h>
#  include <ps5/kernel.h>
#  include <ps5/payload.h>
#endif

#define AGENT_VERSION "1.1.4"
/* nome del processo, quello che mostrano PS5Upload e i gestori di payload
   (al massimo 19 caratteri). È il nome del file: PS5Upload riconosce così che
   il payload è "in esecuzione". Prima: "ps5space-agent" (fino alla 1.0.4),
   "PS5SpaceExplorer" (1.0.5 e 1.0.6). */
#define PROC_NAME "ps5space-agent.elf"
#define AGENT_PROTO   1
#define AGENT_PORT    9314
#define HTTP_PORT     9315           /* interfaccia web servita dalla PS5 */
#define MAX_CLIENTS   16
#define MAX_LINE      65536
#define PBUF          4096           /* lunghezza massima di un percorso */
#define MAX_DEPTH     64
#define MAX_READ      (64u * 1024u * 1024u)
#define MAX_ERR_LINES 50

static char g_root[PBUF] = "";       /* solo test su PC: radice finta */
static int  g_fakedev = 0;           /* solo test: dischi diversi = EXDEV */
static int  g_port = AGENT_PORT;
static int  g_http_port = HTTP_PORT;
static int  g_srv_fd = -1, g_web_fd = -1; /* porte d'ascolto, chiuse su BYE */
static int  g_clients = 0;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
#define AGENT_AUTHID 0x4801000000000013ULL  /* stessa identità di ftpsrv */
static unsigned long long __attribute__((unused)) g_orig_authid = 0; /* identità data dal caricatore */
static int  g_kpipe = 0;            /* 1 = pipe kernel dell'SDK rilasciata */


/* ------------------------------------------------------------ notifiche */
#ifndef AGENT_HOST
typedef struct notify_request {
  char useless1[45];
  char message[3075];
} notify_request_t;

int sceKernelSendNotificationRequest(int, notify_request_t*, size_t, int);
#endif

static void
notify(const char *fmt, ...) {
  char msg[512];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(msg, sizeof msg, fmt, ap);
  va_end(ap);
#ifdef AGENT_HOST
  fprintf(stderr, "%s\n", msg);
#else
  notify_request_t req;
  memset(&req, 0, sizeof req);
  snprintf(req.message, sizeof req.message, "%s", msg);
  sceKernelSendNotificationRequest(0, &req, sizeof req, 0);
#endif
}


/* Registro di avvio in /user/data/ps5space-agent.log: un passaggio per riga,
   così se l'agente si ferma si vede dove (si legge con PS5Upload o via FTP).
   Usa solo open/write/close, già importate. */
#define BOOTLOG_MAX (64 * 1024)
static void
bootlog(const char *fmt, ...) {
  char path[PBUF], line[300];
  snprintf(path, sizeof path, "%s/user/data/ps5space-agent.log", g_root);
  struct stat st;
  int flags = O_WRONLY | O_CREAT | O_APPEND;
  if(!lstat(path, &st) && st.st_size > BOOTLOG_MAX) flags |= O_TRUNC;
  int n = snprintf(line, sizeof line, "%ld [%s] ", (long)time(NULL), AGENT_VERSION);
  va_list ap;
  va_start(ap, fmt);
  n += vsnprintf(line + n, sizeof line - (size_t)n - 1, fmt, ap);
  va_end(ap);
  if(n > (int)sizeof line - 2) n = (int)sizeof line - 2;
  line[n++] = '\n';
  int fd = open(path, flags, 0644);
  if(fd < 0) return;
  (void)!write(fd, line, (size_t)n);
  close(fd);
}


/* ------------------------------------------------------------ output */
typedef struct client {
  int    fd;
  int    dead;            /* il PC ha chiuso: interrompere le operazioni */
  size_t wlen;
  char   wbuf[65536];
  char   in[MAX_LINE];
  size_t inlen;
} client_t;

static void
out_flush(client_t *c) {
  size_t off = 0;
  while(!c->dead && off < c->wlen) {
    ssize_t n = send(c->fd, c->wbuf + off, c->wlen - off, 0);
    if(n <= 0) {
      if(n < 0 && errno == EINTR) {
        continue;
      }
      c->dead = 1;
      break;
    }
    off += (size_t)n;
  }
  c->wlen = 0;
}

static void
out_raw(client_t *c, const char *s, size_t n) {
  while(n > 0 && !c->dead) {
    size_t room = sizeof c->wbuf - c->wlen;
    size_t k = n < room ? n : room;
    memcpy(c->wbuf + c->wlen, s, k);
    c->wlen += k;
    s += k;
    n -= k;
    if(c->wlen == sizeof c->wbuf) {
      out_flush(c);
    }
  }
}

static void
out_str(client_t *c, const char *s) {
  out_raw(c, s, strlen(s));
}

static void
out_fmt(client_t *c, const char *fmt, ...) {
  char buf[1024];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  if(n > 0) {
    out_raw(c, buf, (size_t)n < sizeof buf ? (size_t)n : sizeof buf - 1);
  }
}

/* campo con escape di \ tab e a capo */
static void
out_esc(client_t *c, const char *s) {
  const char *start = s;
  for(; *s; s++) {
    const char *rep = NULL;
    if(*s == '\\') rep = "\\\\";
    else if(*s == '\t') rep = "\\t";
    else if(*s == '\n') rep = "\\n";
    else if(*s == '\r') rep = "\\r";
    if(rep) {
      out_raw(c, start, (size_t)(s - start));
      out_str(c, rep);
      start = s + 1;
    }
  }
  out_raw(c, start, (size_t)(s - start));
}

static void
send_err(client_t *c, int err, const char *what) {
  out_fmt(c, "ERR\t%d\t", err);
  out_esc(c, what ? what : strerror(err));
  out_str(c, "\n");
  out_flush(c);
}

static void
send_ok(client_t *c) {
  out_str(c, "OK\n");
}

static void
send_end(client_t *c) {
  out_str(c, ".\n");
  out_flush(c);
}


/* ------------------------------------------------------------ percorsi */

/* Converte un percorso PS5 (assoluto) nel percorso reale. */
static int
real_path(char *out, size_t n, const char *p) {
  if(!p || p[0] != '/') {
    return EINVAL;
  }
  if(strstr(p, "/../") || !strcmp(p, "/..") ||
     (strlen(p) >= 3 && !strcmp(p + strlen(p) - 3, "/.."))) {
    return EINVAL;
  }
  int k = snprintf(out, n, "%s%s", g_root, p);
  if(k < 0 || (size_t)k >= n) {
    return ENAMETOOLONG;
  }
  /* niente barra finale (tranne la radice) */
  size_t len = strlen(out);
  while(len > 1 && out[len - 1] == '/' && len > strlen(g_root) + 1) {
    out[--len] = 0;
  }
  return 0;
}

static int
path_depth(const char *p) {
  int d = 0;
  for(; *p; p++) {
    if(*p == '/' && p[1]) d++;
  }
  return d;
}

/* Rete di sicurezza minima (le protezioni vere sono nell'app sul PC). */
static int
is_forbidden_target(const char *p) {
  static const char *deny[] = {"/dev", "/proc", "/system", "/system_ex",
                               "/preinst", "/preinst2", "/update", NULL};
  if(path_depth(p) < 2) {
    return 1;           /* radice e cartelle principali */
  }
  /* /user/X, /mnt/X, /mnt/extN/user/X: cartelle principali dei dischi */
  if(path_depth(p) == 2 && (!strncmp(p, "/user/", 6) || !strncmp(p, "/mnt/", 5) ||
                            !strncmp(p, "/data/", 6) || !strncmp(p, "/original_user/", 15))) {
    return 1;
  }
  for(int i = 0; deny[i]; i++) {
    size_t l = strlen(deny[i]);
    if(!strncmp(p, deny[i], l) && (p[l] == 0 || p[l] == '/')) {
      return 1;
    }
  }
  return 0;
}

/* Legge la destinazione di un link come percorso PS5. */
static ssize_t
read_link(const char *real, char *target, size_t n) {
  ssize_t k = readlink(real, target, n - 1);
  if(k < 0) return k;
  target[k] = 0;
  size_t rl = strlen(g_root);
  if(rl && !strncmp(target, g_root, rl) && (target[rl] == '/' || !target[rl])) {
    memmove(target, target + rl, (size_t)k - rl + 1);
    if(!target[0]) strcpy(target, "/");
    k -= (ssize_t)rl;
  }
  return k;
}

static char
type_of(const struct stat *st) {
  if(S_ISLNK(st->st_mode)) return 'l';
  if(S_ISDIR(st->st_mode)) return 'd';
  if(S_ISREG(st->st_mode)) return 'f';
  return 'o';
}

static long long
mtime_of(const struct stat *st) {
#ifdef AGENT_HOST
  return (long long)st->st_mtim.tv_sec;
#else
  return (long long)st->st_mtime;
#endif
}

static void
out_entry(client_t *c, const char *name, const char *real, const struct stat *st) {
  char t = type_of(st);
  out_fmt(c, "E\t%c\t%lld\t%lld\t", t, t == 'f' ? (long long)st->st_size : 0LL,
          mtime_of(st));
  out_esc(c, name);
  if(t == 'l') {
    char target[PBUF];
    ssize_t k = read_link(real, target, sizeof target);
    if(k > 0) {
      out_str(c, "\t");
      out_esc(c, target);
    }
  }
  out_str(c, "\n");
}


/* ------------------------------------------------------------ HELLO / DF */
/* Nome del processo come lo vede il sistema (kinfo_proc, stesso campo letto da
   kill_previous): per controllare dal Test compatibilità che il nome sia giusto. */
static const char *
own_name(void) {
#ifdef AGENT_HOST
  return "host";
#else
  static char name[20];
  int mib[4] = {1, 14, 1, getpid()};      /* CTL_KERN, KERN_PROC, KERN_PROC_PID */
  uint8_t buf[2048];
  size_t size = sizeof buf;
  if(sysctl(mib, 4, buf, &size, NULL, 0) || size < 447 + sizeof name) return "?";
  memcpy(name, &buf[447], sizeof name - 1);
  name[sizeof name - 1] = 0;
  return name;
#endif
}

static void
cmd_hello(client_t *c) {
  send_ok(c);
  out_fmt(c, "V\t%s\nP\t%d\n", AGENT_VERSION, AGENT_PROTO);
#ifndef AGENT_HOST
  out_fmt(c, "FW\t%08x\n", kernel_get_fw_version());
#else
  out_str(c, "FW\thost\n");
#endif
  out_fmt(c, "KP\t%s\n", g_kpipe ? "ok" : "no");
  out_str(c, "PN\t");
  out_esc(c, own_name());
  out_str(c, "\n");
  send_end(c);
}

static void
out_mount(client_t *c, const char *on, const char *fstype, unsigned long long total,
          unsigned long long avail, const char *from) {
  out_str(c, "M\t");
  out_esc(c, on);
  out_str(c, "\t");
  out_esc(c, fstype);
  out_fmt(c, "\t%llu\t%llu\t", total, avail);
  out_esc(c, from);
  out_str(c, "\n");
}

#ifndef AGENT_HOST
/* Totale come lo mostra la PS5: senza la riserva del filesystem
   (f_bfree - f_bavail, ~10% su /user); libero = spazio scrivibile. */
static void
out_statfs(client_t *c, const struct statfs *f) {
  unsigned long long bs = f->f_bsize > 0 ? (unsigned long long)f->f_bsize : 0;
  unsigned long long blocks = f->f_blocks;
  unsigned long long bfree = f->f_bfree > 0 ? (unsigned long long)f->f_bfree : 0;
  unsigned long long avail = f->f_bavail > 0 ? (unsigned long long)f->f_bavail : 0;
  if(!bs || !blocks || f->f_mntonname[0] != '/') return;
  if(bfree > blocks) bfree = blocks;
  if(avail > bfree) avail = bfree;
  unsigned long long total = blocks - (bfree - avail);
  out_mount(c, f->f_mntonname, f->f_fstypename, total * bs, avail * bs, f->f_mntfromname);
}
#endif

static void
cmd_df(client_t *c) {
#ifdef AGENT_HOST
  static const char *cand[] = {"/user", "/system_data", "/mnt/ext0", "/mnt/ext1",
                               "/mnt/usb0", "/mnt/usb1", "/mnt/usb2", "/mnt/usb3",
                               "/mnt/usb4", "/mnt/usb5", "/mnt/usb6", "/mnt/usb7", NULL};
  send_ok(c);
  for(int i = 0; cand[i]; i++) {
    char real[PBUF];
    struct statvfs sv;
    struct stat st;
    if(real_path(real, sizeof real, cand[i]) || lstat(real, &st) || !S_ISDIR(st.st_mode)) {
      continue;
    }
    if(statvfs(real, &sv)) {
      continue;
    }
    out_mount(c, cand[i], "host", (unsigned long long)sv.f_blocks * sv.f_frsize,
              (unsigned long long)sv.f_bavail * sv.f_frsize, "host");
  }
  send_end(c);
#else
  /* Come ShadowMountPlus / PS5-Upload-Suite: tabella dei mount con getfsstat
     (buffer nostro: getmntinfo usa memoria statica, non adatta ai thread),
     più statfs sui percorsi noti nel caso la tabella non li mostri. */
  static const char *cand[] = {"/user", "/system_data", "/data", "/mnt/ext0", "/mnt/ext1",
                               "/mnt/usb0", "/mnt/usb1", "/mnt/usb2", "/mnt/usb3",
                               "/mnt/usb4", "/mnt/usb5", "/mnt/usb6", "/mnt/usb7", NULL};
  struct statfs *mnt = NULL;
  int n = getfsstat(NULL, 0, MNT_NOWAIT);
  if(n > 0) {
    size_t cap = (size_t)n + 16;
    mnt = calloc(cap, sizeof *mnt);
    if(mnt) {
      n = getfsstat(mnt, (long)(cap * sizeof *mnt), MNT_NOWAIT);
      if(n < 0) n = 0;
    } else {
      n = 0;
    }
  } else {
    bootlog("DF: getfsstat %d, errno %d", n, errno);
    n = 0;
  }
  send_ok(c);
  /* nel registro solo un riassunto: i mount sono centinaia (sandbox) */
  static int df_logged;
  int log_df = !df_logged;
  df_logged = 1;
  if(log_df) bootlog("DF: %d mount", n);
  for(int i = 0; i < n; i++) {
    if(log_df && strncmp(mnt[i].f_mntonname, "/mnt/sandbox/", 13))
      bootlog("DF: %s %s", mnt[i].f_mntonname, mnt[i].f_fstypename);
    out_statfs(c, &mnt[i]);
  }
  for(int i = 0; cand[i]; i++) {
    struct statfs sf;
    int seen = 0;
    if(statfs(cand[i], &sf)) {
      if(log_df) bootlog("DF: statfs %s fallita, errno %d", cand[i], errno);
      continue;
    }
    for(int j = 0; j < n && !seen; j++) {
      seen = !strcmp(mnt[j].f_mntonname, sf.f_mntonname);
    }
    if(!seen) out_statfs(c, &sf);
  }
  free(mnt);
  send_end(c);
#endif
}


/* ------------------------------------------------------------ LIST / STAT / READ */
static void
cmd_list(client_t *c, const char *p) {
  char real[PBUF], child[PBUF];
  int err = real_path(real, sizeof real, p);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  DIR *d = opendir(real);
  if(!d) {
    send_err(c, errno, NULL);
    return;
  }
  send_ok(c);
  struct dirent *e;
  while((e = readdir(d)) && !c->dead) {
    if(!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) {
      continue;
    }
    struct stat st;
    snprintf(child, sizeof child, "%s/%s", strcmp(real, "/") ? real : "", e->d_name);
    if(lstat(child, &st)) {
      continue;
    }
    out_entry(c, e->d_name, child, &st);
  }
  closedir(d);
  send_end(c);
}

static void
cmd_stat(client_t *c, const char *p) {
  char real[PBUF];
  struct stat st;
  int err = real_path(real, sizeof real, p);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  if(lstat(real, &st)) {
    send_err(c, errno, NULL);
    return;
  }
  const char *name = strrchr(p, '/');
  name = (name && name[1]) ? name + 1 : p;
  send_ok(c);
  out_entry(c, name, real, &st);
  send_end(c);
}

static void
cmd_read(client_t *c, const char *p, const char *maxs) {
  char real[PBUF];
  struct stat st;
  unsigned long long max = maxs ? strtoull(maxs, NULL, 10) : 262144;
  if(max == 0 || max > MAX_READ) max = MAX_READ;
  int err = real_path(real, sizeof real, p);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  int fd = open(real, O_RDONLY);
  if(fd < 0) {
    send_err(c, errno, NULL);
    return;
  }
  if(fstat(fd, &st) || !S_ISREG(st.st_mode)) {
    close(fd);
    send_err(c, EISDIR, "non è un file");
    return;
  }
  if((unsigned long long)st.st_size > max) {
    close(fd);
    send_err(c, EFBIG, "file troppo grande");
    return;
  }
  size_t size = (size_t)st.st_size, got = 0;
  char *buf = malloc(size ? size : 1);
  if(!buf) {
    close(fd);
    send_err(c, ENOMEM, NULL);
    return;
  }
  while(got < size) {
    ssize_t n = read(fd, buf + got, size - got);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) break;
    got += (size_t)n;
  }
  close(fd);
  out_fmt(c, "OK\t%llu\n", (unsigned long long)got);
  out_raw(c, buf, got);
  out_flush(c);
  free(buf);
}


/* ------------------------------------------------------------ SCAN */
typedef struct vis {
  dev_t dev;
  ino_t ino;
  char *path;
} vis_t;

typedef struct scan {
  client_t *c;
  char real[PBUF];
  char ps5[PBUF];
  char target[PBUF];   /* fuori dalla ricorsione: niente PBUF per livello */
  char **excl;
  int nexcl;
  vis_t *tab;          /* tabella hash (dev, ino) -> primo percorso */
  size_t cap, used;
  unsigned long long nent;
} scan_t;

static size_t
vis_hash(dev_t d, ino_t i, size_t cap) {
  uint64_t h = (uint64_t)d * 0x9E3779B97F4A7C15ull ^ (uint64_t)i * 0xC2B2AE3D27D4EB4Full;
  return (size_t)(h ^ (h >> 29)) & (cap - 1);
}

/* restituisce il primo percorso se (dev,ino) era già visto, altrimenti lo registra */
static const char *
vis_check(scan_t *s, dev_t d, ino_t i, const char *path) {
  if(s->used * 2 >= s->cap) {
    size_t ncap = s->cap ? s->cap * 2 : 4096;
    vis_t *nt = calloc(ncap, sizeof *nt);
    if(!nt) return NULL;
    for(size_t k = 0; k < s->cap; k++) {
      if(s->tab[k].path) {
        size_t h = vis_hash(s->tab[k].dev, s->tab[k].ino, ncap);
        while(nt[h].path) h = (h + 1) & (ncap - 1);
        nt[h] = s->tab[k];
      }
    }
    free(s->tab);
    s->tab = nt;
    s->cap = ncap;
  }
  size_t h = vis_hash(d, i, s->cap);
  while(s->tab[h].path) {
    if(s->tab[h].dev == d && s->tab[h].ino == i) {
      return s->tab[h].path;
    }
    h = (h + 1) & (s->cap - 1);
  }
  s->tab[h].dev = d;
  s->tab[h].ino = i;
  s->tab[h].path = strdup(path);
  s->used++;
  return NULL;
}

static int
is_excluded(scan_t *s, const char *p) {
  for(int i = 0; i < s->nexcl; i++) {
    size_t l = strlen(s->excl[i]);
    if(l > 1 && s->excl[i][l - 1] == '/') l--;
    if(!strncmp(p, s->excl[i], l) && (p[l] == 0 || p[l] == '/')) {
      return 1;
    }
  }
  return 0;
}

static void
scan_dir(scan_t *s, int depth) {
  client_t *c = s->c;
  if(depth > MAX_DEPTH) {
    out_fmt(c, "x\t%d\t", ELOOP);
    out_esc(c, s->ps5);
    out_str(c, "\n");
    return;
  }
  /* per la radice s->real è "" (evita "//nome" nei figli): si apre "/" */
  const char *dir = s->real[0] ? s->real : "/";
  DIR *d = opendir(dir);
  if(!d) {
    int e0 = errno;
    if(depth <= 1) bootlog("scan: %s non leggibile, errno %d", dir, e0);
    errno = e0;
    out_fmt(c, "x\t%d\t", errno);
    out_esc(c, s->ps5);
    out_str(c, "\n");
    return;
  }
  size_t rl = strlen(s->real), pl = strlen(s->ps5);
  struct dirent *e;
  while((e = readdir(d)) && !c->dead) {
    if(!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) {
      continue;
    }
    size_t nl = strlen(e->d_name);
    if(rl + nl + 2 >= PBUF || pl + nl + 2 >= PBUF) {
      continue;
    }
    snprintf(s->real + rl, PBUF - rl, "%s%s", (rl && s->real[rl - 1] == '/') ? "" : "/", e->d_name);
    snprintf(s->ps5 + pl, PBUF - pl, "%s%s", (pl && s->ps5[pl - 1] == '/') ? "" : "/", e->d_name);
    struct stat st;
    if(!lstat(s->real, &st)) {
      char t = type_of(&st);
      s->nent++;
      if(t == 'd') {
        if(is_excluded(s, s->ps5)) {
          out_fmt(c, "s\t%lld\t", mtime_of(&st));
          out_esc(c, s->ps5);
          out_str(c, "\n");
        } else {
          const char *first = vis_check(s, st.st_dev, st.st_ino, s->ps5);
          if(first) {
            out_fmt(c, "a\t%lld\t", mtime_of(&st));
            out_esc(c, s->ps5);
            out_str(c, "\t");
            out_esc(c, first);
            out_str(c, "\n");
          } else {
            out_fmt(c, "d\t%lld\t", mtime_of(&st));
            out_esc(c, s->ps5);
            out_str(c, "\n");
            scan_dir(s, depth + 1);
          }
        }
      } else if(t == 'l') {
        char *target = s->target;
        if(read_link(s->real, target, PBUF) < 0) target[0] = 0;
        out_fmt(c, "l\t%lld\t", mtime_of(&st));
        out_esc(c, s->ps5);
        out_str(c, "\t");
        out_esc(c, target);
        out_str(c, "\n");
      } else {
        out_fmt(c, "f\t%lld\t%lld\t", t == 'f' ? (long long)st.st_size : 0LL, mtime_of(&st));
        out_esc(c, s->ps5);
        out_str(c, "\n");
      }
    }
    s->real[rl] = 0;
    s->ps5[pl] = 0;
  }
  closedir(d);
}

static void
cmd_scan(client_t *c, char **args, int nargs) {
  scan_t *s = calloc(1, sizeof *s);
  if(!s) {
    send_err(c, ENOMEM, NULL);
    return;
  }
  s->c = c;
  s->excl = args + 1;
  s->nexcl = nargs - 1;
  int err = real_path(s->real, sizeof s->real, args[0]);
  if(!err) {
    snprintf(s->ps5, sizeof s->ps5, "%s", args[0]);
    size_t pl = strlen(s->ps5);
    while(pl > 1 && s->ps5[pl - 1] == '/') s->ps5[--pl] = 0;
  }
  struct stat st;
  if(!err && lstat(s->real, &st)) err = errno;
  if(!err && !S_ISDIR(st.st_mode)) err = ENOTDIR;
  if(err) {
    send_err(c, err, NULL);
    free(s);
    return;
  }
  send_ok(c);
  vis_check(s, st.st_dev, st.st_ino, s->ps5);
  out_fmt(c, "d\t%lld\t", mtime_of(&st));
  out_esc(c, s->ps5);
  out_str(c, "\n");
  if(!strcmp(s->real, "/")) s->real[0] = 0;   /* evita "//nome" */
  scan_dir(s, 0);
  out_fmt(c, "n\t%llu\n", s->nent);
  send_end(c);
  for(size_t k = 0; k < s->cap; k++) free(s->tab[k].path);
  free(s->tab);
  free(s);
}


/* ------------------------------------------------------------ DELETE */
typedef struct rmstat {
  client_t *c;
  unsigned long long files, dirs, bytes, errors;
  time_t last;
  dev_t dev;            /* disco della cartella da eliminare */
  int   dev_set;
} rmstat_t;

static void
rm_progress(rmstat_t *r, int force) {
  time_t now = time(NULL);
  if(force || now != r->last) {
    r->last = now;
    out_fmt(r->c, "p\t%llu\t%llu\n", r->files + r->dirs, r->bytes);
    out_flush(r->c);
  }
}

static void
rm_error(rmstat_t *r, int err, const char *real) {
  r->errors++;
  if(r->c && r->errors <= MAX_ERR_LINES) {
    size_t rl = strlen(g_root);
    out_fmt(r->c, "e\t%d\t", err);
    out_esc(r->c, real + rl);
    out_str(r->c, "\n");
  }
}

/* Elimina ricorsivamente (real è un buffer PBUF modificabile). */
static void
rm_tree(rmstat_t *r, char *real, int depth) {
  struct stat st;
  if(r->c && r->c->dead) return;
  if(lstat(real, &st)) {
    rm_error(r, errno, real);
    return;
  }
  if(!r->dev_set) {
    r->dev = st.st_dev;
    r->dev_set = 1;
  } else if(S_ISDIR(st.st_mode) && st.st_dev != r->dev) {
    /* punto di mount (es. ShadowMount) dentro la cartella: mai eliminare
       il contenuto di un altro disco */
    rm_error(r, EXDEV, real);
    return;
  }
  if(S_ISDIR(st.st_mode) && depth < MAX_DEPTH) {
    DIR *d = opendir(real);
    if(!d) {
      rm_error(r, errno, real);
      return;
    }
    size_t rl = strlen(real);
    struct dirent *e;
    while((e = readdir(d))) {
      if(r->c && r->c->dead) break;
      if(!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
      if(rl + strlen(e->d_name) + 2 >= PBUF) {
        rm_error(r, ENAMETOOLONG, real);
        continue;
      }
      snprintf(real + rl, PBUF - rl, "/%s", e->d_name);
      rm_tree(r, real, depth + 1);
      real[rl] = 0;
    }
    closedir(d);
    if(r->c && r->c->dead) return;
    if(rmdir(real)) {
      rm_error(r, errno, real);
    } else {
      r->dirs++;
    }
  } else {
    if(unlink(real)) {
      rm_error(r, errno, real);
    } else {
      r->files++;
      if(S_ISREG(st.st_mode)) r->bytes += (unsigned long long)st.st_size;
    }
  }
  if(r->c) rm_progress(r, 0);
}

static void
cmd_delete(client_t *c, const char *p) {
  char real[PBUF];
  struct stat st;
  int err = real_path(real, sizeof real, p);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  if(is_forbidden_target(p)) {
    send_err(c, EPERM, "percorso protetto");
    return;
  }
  if(lstat(real, &st)) {
    send_err(c, errno, NULL);
    return;
  }
  rmstat_t r;
  memset(&r, 0, sizeof r);
  r.c = c;
  send_ok(c);
  rm_tree(&r, real, 0);
  if(c->dead) return;
  out_fmt(c, "r\t%llu\t%llu\t%llu\t%llu\n", r.files, r.dirs, r.errors, r.bytes);
  send_end(c);
}


/* ------------------------------------------------------------ RENAME / MKDIR */
#ifdef AGENT_HOST
/* Test: simula dischi diversi (/user… vs /mnt/usbN vs /mnt/extN). */
static void
storage_key(const char *p, char *out, size_t n) {
  if(!strncmp(p, "/mnt/", 5)) {
    const char *e = strchr(p + 5, '/');
    size_t l = e ? (size_t)(e - p) : strlen(p);
    snprintf(out, n, "%.*s", (int)l, p);
  } else {
    snprintf(out, n, "/");
  }
}
#endif

static int
same_device(const char *src, const char *dst) {
#ifdef AGENT_HOST
  if(g_fakedev) {
    char a[PBUF], b[PBUF];
    storage_key(src, a, sizeof a);
    storage_key(dst, b, sizeof b);
    return !strcmp(a, b);
  }
#endif
  (void)src;
  (void)dst;
  return 1;
}

static void
cmd_rename(client_t *c, const char *src, const char *dst) {
  char rs[PBUF], rd[PBUF];
  struct stat st;
  int err = real_path(rs, sizeof rs, src);
  if(!err) err = real_path(rd, sizeof rd, dst);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  if(is_forbidden_target(src) || is_forbidden_target(dst)) {
    send_err(c, EPERM, "percorso protetto");
    return;
  }
  if(!lstat(rd, &st)) {
    send_err(c, EEXIST, "la destinazione esiste già");
    return;
  }
  if(!same_device(src, dst)) {
    send_err(c, EXDEV, NULL);
    return;
  }
  if(rename(rs, rd)) {
    send_err(c, errno, NULL);
    return;
  }
  send_ok(c);
  send_end(c);
}

static void
cmd_mkdir(client_t *c, const char *p) {
  char real[PBUF];
  int err = real_path(real, sizeof real, p);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  if(mkdir(real, 0777)) {
    send_err(c, errno, NULL);
    return;
  }
  send_ok(c);
  send_end(c);
}


/* ------------------------------------------------------------ MOVE (tra dischi) */
typedef struct cp {
  client_t *c;
  unsigned long long done, total;
  time_t last;
  int err;
  int created;          /* la destinazione principale è stata creata da noi */
  dev_t dev;            /* disco della sorgente */
  int dev_set;
  char errpath[PBUF];
  char target[PBUF];
  char *buf;
} cp_t;

/* real è un buffer PBUF modificabile (riportato com'era all'uscita) */
static void
du(char *real, unsigned long long *bytes, int depth) {
  struct stat st;
  if(lstat(real, &st)) return;
  if(S_ISREG(st.st_mode)) {
    *bytes += (unsigned long long)st.st_size;
    return;
  }
  if(!S_ISDIR(st.st_mode) || depth > MAX_DEPTH) return;
  DIR *d = opendir(real);
  if(!d) return;
  size_t rl = strlen(real);
  struct dirent *e;
  while((e = readdir(d))) {
    if(!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
    if(rl + strlen(e->d_name) + 2 >= PBUF) continue;
    snprintf(real + rl, PBUF - rl, "/%s", e->d_name);
    du(real, bytes, depth + 1);
    real[rl] = 0;
  }
  closedir(d);
}

static void
cp_fail(cp_t *k, int err, const char *real) {
  if(!k->err) {
    k->err = err;
    snprintf(k->errpath, sizeof k->errpath, "%s", real + strlen(g_root));
  }
}

static void
cp_progress(cp_t *k) {
  time_t now = time(NULL);
  if(now != k->last) {
    k->last = now;
    out_fmt(k->c, "p\t%llu\t%llu\n", k->done, k->total);
    out_flush(k->c);
  }
}

static void
cp_file(cp_t *k, const char *src, const char *dst, const struct stat *st) {
  int in = open(src, O_RDONLY);
  if(in < 0) {
    cp_fail(k, errno, src);
    return;
  }
  int out = open(dst, O_WRONLY | O_CREAT | O_EXCL, st->st_mode & 0777);
  if(out < 0) {
    cp_fail(k, errno, dst);
    close(in);
    return;
  }
  k->created = 1;
  for(;;) {
    if(k->c->dead) {
      cp_fail(k, ECANCELED, src);
      break;
    }
    ssize_t n = read(in, k->buf, 1 << 20);
    if(n < 0 && errno == EINTR) continue;
    if(n < 0) {
      cp_fail(k, errno, src);
      break;
    }
    if(n == 0) break;
    ssize_t off = 0;
    while(off < n) {
      ssize_t w = write(out, k->buf + off, (size_t)(n - off));
      if(w < 0 && errno == EINTR) continue;
      if(w <= 0) {
        cp_fail(k, w < 0 ? errno : ENOSPC, dst);
        break;
      }
      off += w;
    }
    if(k->err) break;
    k->done += (unsigned long long)n;
    cp_progress(k);
  }
  if(close(out) && !k->err) cp_fail(k, errno, dst);
  close(in);
  if(!k->err) {
    struct timeval tv[2];
    tv[0].tv_sec = tv[1].tv_sec = (time_t)mtime_of(st);
    tv[0].tv_usec = tv[1].tv_usec = 0;
    utimes(dst, tv);
  }
}

static void
cp_tree(cp_t *k, char *src, char *dst, int depth) {
  struct stat st;
  if(k->err) return;
  if(lstat(src, &st)) {
    cp_fail(k, errno, src);
    return;
  }
  if(!k->dev_set) {
    k->dev = st.st_dev;
    k->dev_set = 1;
  } else if(S_ISDIR(st.st_mode) && st.st_dev != k->dev) {
    cp_fail(k, EXDEV, src);       /* mount annidato: non si sposta */
    return;
  }
  if(S_ISDIR(st.st_mode)) {
    if(depth > MAX_DEPTH) {
      cp_fail(k, ELOOP, src);
      return;
    }
    if(mkdir(dst, (st.st_mode & 0777) | 0700)) {
      cp_fail(k, errno, dst);
      return;
    }
    k->created = 1;
    DIR *d = opendir(src);
    if(!d) {
      cp_fail(k, errno, src);
      return;
    }
    size_t sl = strlen(src), dl = strlen(dst);
    struct dirent *e;
    while(!k->err && (e = readdir(d))) {
      if(!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
      size_t nl = strlen(e->d_name);
      if(sl + nl + 2 >= PBUF || dl + nl + 2 >= PBUF) {
        cp_fail(k, ENAMETOOLONG, src);
        break;
      }
      snprintf(src + sl, PBUF - sl, "/%s", e->d_name);
      snprintf(dst + dl, PBUF - dl, "/%s", e->d_name);
      cp_tree(k, src, dst, depth + 1);
      src[sl] = 0;
      dst[dl] = 0;
    }
    closedir(d);
  } else if(S_ISLNK(st.st_mode)) {
    char *target = k->target;
    ssize_t n = readlink(src, target, PBUF - 1);
    if(n < 0) {
      cp_fail(k, errno, src);
      return;
    }
    target[n] = 0;
    if(symlink(target, dst)) cp_fail(k, errno, dst);
    else k->created = 1;
  } else if(S_ISREG(st.st_mode)) {
    cp_file(k, src, dst, &st);
  }
}

static void
cmd_move(client_t *c, const char *src, const char *dst) {
  char rs[PBUF], rd[PBUF];
  struct stat st;
  int err = real_path(rs, sizeof rs, src);
  if(!err) err = real_path(rd, sizeof rd, dst);
  if(err) {
    send_err(c, err, NULL);
    return;
  }
  if(is_forbidden_target(src) || is_forbidden_target(dst)) {
    send_err(c, EPERM, "percorso protetto");
    return;
  }
  if(lstat(rs, &st)) {
    send_err(c, errno, NULL);
    return;
  }
  if(!lstat(rd, &st)) {
    send_err(c, EEXIST, "la destinazione esiste già");
    return;
  }
  cp_t k;
  memset(&k, 0, sizeof k);
  k.c = c;
  k.buf = malloc(1 << 20);
  if(!k.buf) {
    send_err(c, ENOMEM, NULL);
    return;
  }
  send_ok(c);
  du(rs, &k.total, 0);
  out_fmt(c, "p\t0\t%llu\n", k.total);
  out_flush(c);
  cp_tree(&k, rs, rd, 0);
  free(k.buf);
  rmstat_t r;
  memset(&r, 0, sizeof r);
  if(k.err) {
    /* copia fallita o annullata: si rimuove solo la copia parziale, che
       abbiamo creato noi (la destinazione non esisteva) */
    if(k.created) rm_tree(&r, rd, 0);
    if(c->dead) return;
    out_fmt(c, "e\t%d\t", k.err);
    out_esc(c, k.errpath);
    out_str(c, "\n");
    out_fmt(c, "r\tcopyfail\t%llu\n", k.done);
    send_end(c);
    return;
  }
  /* copia completa: ora si elimina l'originale */
  rm_tree(&r, rs, 0);
  if(c->dead) return;
  out_fmt(c, "r\t%s\t%llu\t%llu\n", r.errors ? "deletefail" : "ok", k.done, r.errors);
  send_end(c);
}


/* ------------------------------------------------------------ richieste */
static int
unescape(char *s) {
  char *w = s;
  for(char *r = s; *r; r++) {
    if(*r == '\\' && r[1]) {
      r++;
      *w++ = *r == 't' ? '\t' : *r == 'n' ? '\n' : *r == 'r' ? '\r' : *r;
    } else {
      *w++ = *r;
    }
  }
  *w = 0;
  return 0;
}

/* legge una riga (senza \n); 1 = ok, 0 = connessione chiusa */
static int
read_line(client_t *c, char **line) {
  for(;;) {
    char *nl = memchr(c->in, '\n', c->inlen);
    if(nl) {
      *nl = 0;
      *line = c->in;
      return 1;
    }
    if(c->inlen >= sizeof c->in - 1) {
      return 0;     /* riga troppo lunga */
    }
    ssize_t n = recv(c->fd, c->in + c->inlen, sizeof c->in - 1 - c->inlen, 0);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) return 0;
    c->inlen += (size_t)n;
  }
}

static void
consume_line(client_t *c, size_t used) {
  memmove(c->in, c->in + used, c->inlen - used);
  c->inlen -= used;
}

static int
handle(client_t *c, char *line) {
  char *args[64];
  int n = 0;
  size_t len = strlen(line);
  if(len && line[len - 1] == '\r') line[len - 1] = 0;
  char *p = line;
  args[n++] = p;
  while((p = strchr(p, '\t')) && n < 64) {
    *p++ = 0;
    args[n++] = p;
  }
  for(int i = 0; i < n; i++) unescape(args[i]);
  const char *cmd = args[0];
  int na = n - 1;
  char **a = args + 1;

  if(!strcmp(cmd, "HELLO") || !strcmp(cmd, "PING")) cmd_hello(c);
  else if(!strcmp(cmd, "DF")) cmd_df(c);
  else if(!strcmp(cmd, "LIST") && na >= 1) cmd_list(c, a[0]);
  else if(!strcmp(cmd, "STAT") && na >= 1) cmd_stat(c, a[0]);
  else if(!strcmp(cmd, "READ") && na >= 1) cmd_read(c, a[0], na >= 2 ? a[1] : NULL);
  else if(!strcmp(cmd, "SCAN") && na >= 1) cmd_scan(c, a, na);
  else if(!strcmp(cmd, "DELETE") && na >= 1) cmd_delete(c, a[0]);
  else if(!strcmp(cmd, "RENAME") && na >= 2) cmd_rename(c, a[0], a[1]);
  else if(!strcmp(cmd, "MOVE") && na >= 2) cmd_move(c, a[0], a[1]);
  else if(!strcmp(cmd, "MKDIR") && na >= 1) cmd_mkdir(c, a[0]);
  else if(!strcmp(cmd, "BYE")) {
    send_ok(c);
    send_end(c);
    return -1;
  } else if(!strcmp(cmd, "QUIT")) {
    return 0;
  } else {
    send_err(c, ENOSYS, "comando sconosciuto");
  }
  return 1;
}


/* ------------------------------------------------------------ interfaccia web
 *
 * Sulla porta HTTP_PORT l'agente serve anche l'interfaccia (file inclusi
 * nell'ELF, vedi gen_webui.py) e accetta i comandi del protocollo via HTTP:
 *
 *   GET  /, /app.js, ...      file dell'interfaccia (gzip)
 *   POST /cmd                 corpo = una riga di comando (come sulla 9314);
 *                             risposta = la stessa risposta testuale, in
 *                             streaming, poi la connessione si chiude.
 *
 * Sicurezza (l'agente non ha password, come i server FTP dei payload):
 *  - /cmd richiede l'header "X-PS5Space: 1": un sito esterno aperto nel
 *    browser non può aggiungerlo senza un preflight CORS, che qui non viene
 *    mai concesso, quindi non può mandare comandi alla PS5;
 *  - l'header Host deve essere un indirizzo IP (o localhost): blocca gli
 *    attacchi di DNS rebinding;
 *  - se c'è l'header Origin deve corrispondere a Host;
 *  - BYE e QUIT non sono accettati via web.
 */
#include "webui.h"

/* confronto senza maiuscole/minuscole, solo ASCII */
static int
ascii_ieq(const char *a, const char *b) {
  for(; *a && *b; a++, b++) {
    char x = *a, y = *b;
    if(x >= 'A' && x <= 'Z') x = (char)(x - 'A' + 'a');
    if(y >= 'A' && y <= 'Z') y = (char)(y - 'A' + 'a');
    if(x != y) return 0;
  }
  return *a == *b;
}

/* Host accettato: IPv4 numerico, [IPv6] o localhost, con porta facoltativa */
static int
http_host_ok(const char *h) {
  if(!h || !*h) return 0;
  if(h[0] == '[') return strchr(h, ']') != NULL;
  if(!strncmp(h, "localhost", 9) && (h[9] == 0 || h[9] == ':')) return 1;
  int dots = 0, digits = 0;
  for(const char *p = h; *p && *p != ':'; p++) {
    if(*p == '.') {
      if(!digits) return 0;
      dots++;
      digits = 0;
    } else if(*p >= '0' && *p <= '9') {
      if(++digits > 3) return 0;
    } else {
      return 0;
    }
  }
  return dots == 3 && digits > 0;
}

static void
http_head(client_t *c, int code, const char *reason, const char *ctype, long long len,
          const char *extra) {
  out_fmt(c, "HTTP/1.1 %d %s\r\n", code, reason);
  out_fmt(c, "Content-Type: %s\r\n", ctype);
  if(len >= 0) out_fmt(c, "Content-Length: %lld\r\n", len);
  out_str(c, "Cache-Control: no-store\r\n"
             "X-Content-Type-Options: nosniff\r\n"
             "X-Frame-Options: DENY\r\n"
             "Connection: close\r\n");
  if(extra) out_str(c, extra);
  out_str(c, "\r\n");
}

static void
http_error(client_t *c, int code, const char *reason, const char *msg) {
  http_head(c, code, reason, "text/plain; charset=utf-8", (long long)strlen(msg), NULL);
  out_str(c, msg);
  out_flush(c);
}

static void
http_handle(client_t *c) {
  /* intestazione completa (fino a una riga vuota) */
  char *end = NULL;
  for(;;) {
    c->in[c->inlen] = 0;
    end = strstr(c->in, "\r\n\r\n");
    if(end) break;
    if(c->inlen >= sizeof c->in - 1) {
      http_error(c, 431, "Request Header Fields Too Large", "intestazione troppo lunga");
      return;
    }
    ssize_t n = recv(c->fd, c->in + c->inlen, sizeof c->in - 1 - c->inlen, 0);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) return;
    c->inlen += (size_t)n;
  }
  *end = 0;
  size_t head_len = (size_t)(end - c->in) + 4;

  /* riga di richiesta: METODO PERCORSO VERSIONE */
  char *line = c->in;
  char *eol = strstr(line, "\r\n");
  if(eol) *eol = 0;
  char *method = line;
  char *target = strchr(method, ' ');
  if(!target) {
    http_error(c, 400, "Bad Request", "richiesta non valida");
    return;
  }
  *target++ = 0;
  char *sp = strchr(target, ' ');
  if(sp) *sp = 0;
  char *q = strchr(target, '?');
  if(q) *q = 0;

  const char *host = NULL, *origin = NULL, *custom = NULL;
  long long clen = 0;
  for(char *h = eol ? eol + 2 : NULL; h && *h;) {
    char *next = strstr(h, "\r\n");
    if(next) {
      *next = 0;
      next += 2;
    }
    char *colon = strchr(h, ':');
    if(colon) {
      *colon = 0;
      char *v = colon + 1;
      while(*v == ' ' || *v == '\t') v++;
      if(ascii_ieq(h, "Host")) host = v;
      else if(ascii_ieq(h, "Origin")) origin = v;
      else if(ascii_ieq(h, "X-PS5Space")) custom = v;
      else if(ascii_ieq(h, "Content-Length")) {
        clen = 0;
        for(; *v >= '0' && *v <= '9' && clen < 100000000; v++) clen = clen * 10 + (*v - '0');
      }
    }
    h = next;
  }

  if(!http_host_ok(host)) {
    http_error(c, 403, "Forbidden", "apri l'interfaccia usando l'indirizzo IP della PS5");
    return;
  }

  if(!strcmp(method, "GET") || !strcmp(method, "HEAD")) {
    const char *path = !strcmp(target, "/") ? "/index.html" : target;
    for(int i = 0; i < WEBUI_COUNT; i++) {
      if(strcmp(WEBUI_FILES[i].path, path)) continue;
      http_head(c, 200, "OK", WEBUI_FILES[i].mime, (long long)WEBUI_FILES[i].len,
                "Content-Encoding: gzip\r\n"
                "Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:\r\n");
      if(method[0] == 'G') out_raw(c, (const char*)WEBUI_FILES[i].data, WEBUI_FILES[i].len);
      out_flush(c);
      return;
    }
    http_error(c, 404, "Not Found", "non trovato");
    return;
  }

  if(strcmp(method, "POST") || strcmp(target, "/cmd")) {
    http_error(c, 405, "Method Not Allowed", "non consentito");
    return;
  }
  if(!custom || strcmp(custom, "1")) {
    http_error(c, 403, "Forbidden", "header X-PS5Space mancante");
    return;
  }
  if(origin) {
    const char *o = origin;
    if(!strncmp(o, "http://", 7)) o += 7;
    if(strcmp(o, host)) {
      http_error(c, 403, "Forbidden", "origine non consentita");
      return;
    }
  }
  if(clen <= 0 || clen >= (long long)(sizeof c->in - 1)) {
    http_error(c, 413, "Payload Too Large", "comando vuoto o troppo lungo");
    return;
  }

  /* corpo: sposta in testa al buffer ciò che è già arrivato, poi il resto */
  size_t have = c->inlen - head_len;
  memmove(c->in, c->in + head_len, have);
  c->inlen = have;
  while(c->inlen < (size_t)clen) {
    ssize_t n = recv(c->fd, c->in + c->inlen, (size_t)clen - c->inlen, 0);
    if(n < 0 && errno == EINTR) continue;
    if(n <= 0) return;
    c->inlen += (size_t)n;
  }
  c->in[clen] = 0;
  char *nl = memchr(c->in, '\n', (size_t)clen);
  if(nl) *nl = 0;
  if(!strncmp(c->in, "BYE", 3) || !strncmp(c->in, "QUIT", 4)) {
    http_error(c, 403, "Forbidden", "comando non disponibile via web");
    return;
  }
  http_head(c, 200, "OK", "text/plain; charset=utf-8", -1, NULL);
  handle(c, c->in);
  out_flush(c);
}

static void *
http_thread(void *arg) {
  client_t *c = arg;
  http_handle(c);
  close(c->fd);
  free(c);
  pthread_mutex_lock(&g_lock);
  g_clients--;
  pthread_mutex_unlock(&g_lock);
  return NULL;
}

static void *
client_thread(void *arg) {
  client_t *c = arg;
  char *line;
  int rc = 1;
  out_fmt(c, "PS5SPACE\t%d\t%s\n", AGENT_PROTO, AGENT_VERSION);
  out_flush(c);
  while(!c->dead && read_line(c, &line)) {
    size_t used = strlen(line) + 1;     /* prima che handle() spezzi la riga */
    rc = handle(c, line);
    consume_line(c, used);
    if(rc <= 0) break;
  }
  close(c->fd);
  free(c);
  pthread_mutex_lock(&g_lock);
  g_clients--;
  pthread_mutex_unlock(&g_lock);
  if(rc < 0) {
    bootlog("chiuso su richiesta (BYE)");
    notify("PS5 Space Explorer: agente chiuso");
    /* chiude subito le porte d'ascolto, così il nuovo agente le trova libere
       anche se l'uscita del processo dovesse tardare */
    if(g_srv_fd >= 0) close(g_srv_fd);
    if(g_web_fd >= 0) close(g_web_fd);
    exit(0);
  }
  return NULL;
}


/* ------------------------------------------------------------ server */

/* Chiede a un agente già in esecuzione (versione precedente) di chiudersi. */
static void
ask_previous_to_quit(void) {
  int fd = socket(AF_INET, SOCK_STREAM, 0);
  if(fd < 0) return;
  struct sockaddr_in a;
  memset(&a, 0, sizeof a);
  a.sin_family = AF_INET;
  a.sin_port = htons((uint16_t)g_port);
  a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  struct timeval tv = {3, 0};
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
  if(!connect(fd, (struct sockaddr*)&a, sizeof a)) {
    char buf[256];
    (void)!recv(fd, buf, sizeof buf, 0);
    (void)!send(fd, "BYE\n", 4, 0);
    (void)!recv(fd, buf, sizeof buf, 0);
  }
  close(fd);
}

#ifndef AGENT_HOST
/* Se un agente vecchio è bloccato e non risponde a BYE: lo si termina come fa
   ftpsrv con le sue copie (stesso metodo, stessi offset di kinfo_proc). */
static void
kill_previous(void) {
  int mib[4] = {1, 14, 8, 0};
  pid_t me = getpid();
  size_t size = 0;
  if(sysctl(mib, 4, NULL, &size, NULL, 0) || !size) return;
  size += 16 * 1024;
  uint8_t *buf = malloc(size);
  if(!buf) return;
  if(!sysctl(mib, 4, buf, &size, NULL, 0)) {
    for(uint8_t *p = buf; p + 460 < buf + size;) {
      int sz = *(int*)p;
      if(sz <= 0) break;
      pid_t pid = *(pid_t*)&p[72];
      const char *tdname = (const char*)&p[447];
      if(pid != me && (!strncmp(tdname, "ps5space-agent", 14) ||     /* anche .elf */
                       !strncmp(tdname, "PS5SpaceExplorer", 17))) {
        kill(pid, SIGKILL);
      }
      p += sz;
    }
  }
  free(buf);
}
#endif

#ifndef AGENT_HOST
/*
 * Rilascio della pipe kernel dell'SDK (stesso metodo di BFpilot, kernel_guard.c).
 *
 * Per leggere/scrivere la memoria del kernel l'SDK punta il buffer di una pipe
 * all'indirizzo voluto con una dimensione finta di 1 GB e lo lascia lì
 * (crt/kernel.c, kernel_copyin/kernel_copyout). Quando il processo termina il
 * kernel "libera" quel buffer: se l'intervallo tocca la mappa delle pipe, si
 * rompono le pipe di altri processi e la console può bloccarsi.
 * Qui si stacca il buffer (puntatore NULL, dimensione piccola non nulla: una
 * opzione tutta a zero farebbe liberare la pipe al kernel). Dopo questa
 * chiamata l'agente non usa più la memoria del kernel, quindi può terminare in
 * qualsiasi modo (QUIT, BYE, kill da una versione nuova, crash) senza rischi.
 * kernel_get_fw_version() usa una syscall normale, non la pipe.
 *
 * struct pipebuf: cnt +0, in +4, out +8, size +12, buffer +16 (8 byte).
 * Una scrittura di 20 byte da +4 copre in, out, size e il puntatore; l'ultima
 * parola corrisponde all'indice d'interfaccia di IPV6_PKTINFO e deve essere 0.
 */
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

/* Avvia il thread per una connessione accettata (limite MAX_CLIENTS in tutto). */
static void
spawn_client(int fd, void *(*fn)(void*), int idle_secs, const char *busy_msg) {
  pthread_mutex_lock(&g_lock);
  int full = g_clients >= MAX_CLIENTS;
  if(!full) g_clients++;
  pthread_mutex_unlock(&g_lock);
  if(full) {
    (void)!send(fd, busy_msg, strlen(busy_msg), 0);
    close(fd);
    return;
  }
  setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &(int){1}, sizeof(int));
  struct timeval tv = {idle_secs, 0};  /* nessuna richiesta per troppo tempo: chiude */
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
  struct timeval stv = {120, 0};       /* PC/telefono sparito durante un invio */
  setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof stv);
  setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &(int){1}, sizeof(int));
  client_t *c = calloc(1, sizeof *c);
  if(!c) {
    close(fd);
    pthread_mutex_lock(&g_lock);
    g_clients--;
    pthread_mutex_unlock(&g_lock);
    return;
  }
  c->fd = fd;
  pthread_t t;
  pthread_attr_t attr;
  pthread_attr_init(&attr);
  pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
  pthread_attr_setstacksize(&attr, 1024 * 1024);
  if(pthread_create(&t, &attr, fn, c)) {
    close(fd);
    free(c);
    pthread_mutex_lock(&g_lock);
    g_clients--;
    pthread_mutex_unlock(&g_lock);
  }
  pthread_attr_destroy(&attr);
}

/* ------------------------------------------------------- icona nel menu */
/* L'icona in "Contenuti multimediali" la crea l'agente stesso, la prima volta
   (e di nuovo solo se sparisce). Le librerie di installazione NON sono tra le
   dipendenze dell'ELF (con -lSceAppInstUtil la 1.0.4/1.0.5 non partivano):
   si caricano con dlopen del crt dell'SDK solo dopo che le porte sono aperte e
   la notifica è partita, quindi un problema qui non ferma l'agente.
   dlopen legge la memoria kernel: va fatto prima di rilasciare la pipe.
   ps5space-icona.elf (icona.c) resta come alternativa. */
#include "tile.h"

static int
tile_present(void) {
  char p[PBUF];
  struct stat st;
  snprintf(p, sizeof p, "%s/user/app/" TILE_TITLE_ID "/sce_sys/param.json", g_root);
  return !lstat(p, &st) && S_ISREG(st.st_mode);
}

#ifndef AGENT_HOST
void *__dlopen(const char *, int);       /* crt dell'SDK (rtld_dlfcn.c) */
void *__dlsym(void *, const char *);
#define TILE_RTLD_NOW 2

char *__dlerror(void);

typedef int (*tile_all_fn)(void *);

static void
tile_load(int (**init)(void), int (**inst)(const char*, const char*, void*),
          tile_all_fn *all, int pass) {
  /* stesse librerie del campione install_app dell'SDK */
  static const char *deps[] = {"libSceIpmi.sprx", "libSceUserService.sprx",
                               "libSceSystemService.sprx", NULL};
  for(int i = 0; deps[i]; i++) {
    if(!__dlopen(deps[i], TILE_RTLD_NOW))
      bootlog("icona[%d]: %s non caricata: %s", pass, deps[i], __dlerror());
  }
  void *lib = __dlopen("libSceAppInstUtil.sprx", TILE_RTLD_NOW);
  if(!lib) {
    bootlog("icona[%d]: libSceAppInstUtil non caricata: %s", pass, __dlerror());
    return;
  }
  *init = (int (*)(void))__dlsym(lib, "sceAppInstUtilInitialize");
  if(!*init) bootlog("icona[%d]: sceAppInstUtilInitialize assente: %s", pass, __dlerror());
  *inst = (int (*)(const char*, const char*, void*))__dlsym(lib, "sceAppInstUtilAppInstallTitleDir");
  if(!*inst) bootlog("icona[%d]: AppInstallTitleDir assente: %s", pass, __dlerror());
  *all = (tile_all_fn)__dlsym(lib, "sceAppInstUtilAppInstallAll");
  if(*init && (*inst || *all)) return;
  /* come BFpilot: simbolo cercato per NID nella libreria già caricata
     (sul 13.60 __dlsym non trova AppInstallTitleDir per nome) */
  uint32_t h = 0;
  if(kernel_dynlib_handle(-1, "libSceAppInstUtil.sprx", &h)) {
    bootlog("icona[%d]: handle della libreria non trovato", pass);
    return;
  }
  if(!*init) *init = (int (*)(void))kernel_dynlib_resolve(-1, h, "540lotO7oHE");
  if(!*inst) *inst = (int (*)(const char*, const char*, void*))kernel_dynlib_resolve(-1, h, "Wudg3Xe3heE");
  if(!*all) *all = (tile_all_fn)kernel_dynlib_resolve(-1, h, "+scQA5stvjs");
  bootlog("icona[%d]: per NID init %s, install %s, install_all %s", pass,
          *init ? "ok" : "assente", *inst ? "ok" : "assente", *all ? "ok" : "assente");
}

/* 1 se l'icona è stata registrata */
static int
install_tile(void) {
  int rc = tile_write_files(g_http_port);
  if(rc) {
    bootlog("icona: file non scritti, errore %d", -rc);
    notify("PS5 Space Explorer: icona non creata (errore %d)", -rc);
    return 0;
  }
  bootlog("icona: file scritti, carico le librerie");
  char p[PBUF];
  snprintf(p, sizeof p, "%s/user/app/" TILE_TITLE_ID "/sce_sys/param.json", g_root);
  int (*init)(void) = NULL;
  int (*inst)(const char*, const char*, void*) = NULL;
  tile_all_fn all = NULL;
  /* 1° tentativo con l'identità di lettura (ftpsrv); 2° con quella con cui il
     caricatore ha avviato il payload, come quando le librerie sono linkate */
  int swapped = 0;                      /* identità originale da ripristinare */
  for(int pass = 0; pass < 2 && (!init || (!inst && !all)); pass++) {
    if(pass == 1) {
      if(!g_orig_authid || g_orig_authid == AGENT_AUTHID) break;
      kernel_set_ucred_authid(getpid(), g_orig_authid);
      swapped = 1;
    }
    tile_load(&init, &inst, &all, pass);
  }
  rc = -1;
  /* come BFpilot: AppInstallTitleDir, e se manca o rifiuta AppInstallAll */
  if(init && (inst || all) && !(rc = init())) {
    if(inst) {
      rc = inst(TILE_TITLE_ID, "/user/app/", NULL);
      if(rc) bootlog("icona: AppInstallTitleDir 0x%08x, provo AppInstallAll", (unsigned)rc);
    }
    if((!inst || rc) && all) rc = all(NULL);
  }
  if(swapped) kernel_set_ucred_authid(getpid(), AGENT_AUTHID);
  if(!init || (!inst && !all)) {
    notify("PS5 Space Explorer: icona non creata, libreria di installazione non disponibile. "
           "Mandami le righe \"icona:\" di /user/data/ps5space-agent.log");
    unlink(p);                            /* ritenta al prossimo avvio */
    return 0;
  }
  if(rc) {
    bootlog("icona: registrazione fallita 0x%08x", (unsigned)rc);
    notify("PS5 Space Explorer: icona non registrata (0x%08x)", (unsigned)rc);
    unlink(p);
    return 0;
  }
  bootlog("icona: registrata");
  return 1;
}
#endif

static int
listen_on(int port) {
  int fd = socket(AF_INET, SOCK_STREAM, 0);
  if(fd < 0) return -1;
  setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &(int){1}, sizeof(int));
  struct sockaddr_in a;
  memset(&a, 0, sizeof a);
  a.sin_family = AF_INET;
  a.sin_port = htons((uint16_t)port);
  a.sin_addr.s_addr = htonl(INADDR_ANY);
  if(bind(fd, (struct sockaddr*)&a, sizeof a) || listen(fd, 16)) {
    close(fd);
    return -1;
  }
  return fd;
}

static void *
http_accept_loop(void *arg) {
  int srv = (int)(intptr_t)arg;
  for(;;) {
    int fd = accept(srv, NULL, NULL);
    if(fd < 0) {
      if(errno == EINTR) continue;
      sleep(1);
      continue;
    }
    spawn_client(fd, http_thread, 30,
                 "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
  }
  return NULL;
}

static void
announce(int web) {
  struct ifaddrs *ifa = NULL, *i;
  char ip[INET_ADDRSTRLEN];
  int shown = 0;
  if(getifaddrs(&ifa) == 0) {
    for(i = ifa; i; i = i->ifa_next) {
      if(!i->ifa_addr || i->ifa_addr->sa_family != AF_INET) continue;
      if(!strncmp(i->ifa_name, "lo", 2)) continue;
      inet_ntop(AF_INET, &((struct sockaddr_in*)i->ifa_addr)->sin_addr, ip, sizeof ip);
      if(!strncmp(ip, "0.", 2)) continue;
      if(web && tile_present()) notify("PS5 Space Explorer attivo: aprilo da Contenuti multimediali "
                                  "o da http://%s:%d nel browser", ip, g_http_port);
      else if(web) notify("PS5 Space Explorer attivo: apri http://%s:%d nel browser", ip, g_http_port);
      else notify("PS5 Space Explorer: agente attivo su %s:%d", ip, g_port);
      shown = 1;
    }
    freeifaddrs(ifa);
  }
  if(!shown) notify("PS5 Space Explorer: agente attivo sulla porta %d", g_port);
  if(!web) notify("PS5 Space Explorer: porta %d occupata, interfaccia web non disponibile",
                  g_http_port);
}

int
main(int argc, char *argv[]) {
  for(int i = 1; i < argc; i++) {
    if(!strcmp(argv[i], "--root") && i + 1 < argc) {
      snprintf(g_root, sizeof g_root, "%s", argv[++i]);
      size_t l = strlen(g_root);
      while(l > 0 && g_root[l - 1] == '/') g_root[--l] = 0;
    } else if(!strcmp(argv[i], "--port") && i + 1 < argc) {
      g_port = atoi(argv[++i]);
      g_http_port = g_port + 1;
    } else if(!strcmp(argv[i], "--http-port") && i + 1 < argc) {
      g_http_port = atoi(argv[++i]);
    } else if(!strcmp(argv[i], "--fake-devices")) {
      g_fakedev = 1;
    }
  }

#ifndef AGENT_HOST
  /* Avvio identico alla 1.0.3 (l'ultima partita sulla PS5 dell'utente): la
     1.0.5-1.0.7 rinominavano il thread con thr_set_name/thr_self prima di
     tutto il resto; tolto, il nome in PS5Upload restava comunque payload.elf. */
  notify("PS5 Space Explorer: avvio agente %s...", AGENT_VERSION);
  bootlog("avvio pid %d", (int)getpid());
  /* stessi privilegi usati da ftpsrv per leggere tutto il filesystem */
  g_orig_authid = kernel_get_ucred_authid(getpid());
  kernel_set_ucred_authid(getpid(), AGENT_AUTHID);
  bootlog("authid ok (prima 0x%016llx)", (unsigned long long)g_orig_authid);
#else
  g_kpipe = 1;
#endif
  signal(SIGPIPE, SIG_IGN);

  int srv = -1;
  for(int attempt = 0; attempt < 8; attempt++) {
    srv = socket(AF_INET, SOCK_STREAM, 0);
    if(srv < 0) {
      bootlog("socket fallita, errno %d", errno);
      notify("PS5 Space Explorer: errore di rete (%d), agente non avviato", errno);
      return 1;
    }
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &(int){1}, sizeof(int));
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons((uint16_t)g_port);
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    if(!bind(srv, (struct sockaddr*)&a, sizeof a) && !listen(srv, 16)) {
      g_srv_fd = srv;
      break;
    }
    bootlog("porta %d occupata (tentativo %d, errno %d)", g_port, attempt + 1, errno);
    close(srv);
    srv = -1;
    if(attempt == 0) ask_previous_to_quit();
#ifndef AGENT_HOST
    if(attempt == 2) kill_previous();
#endif
    sleep(1);
  }
  if(srv < 0) {
    bootlog("porta %d ancora occupata: esco", g_port);
    notify("PS5 Space Explorer: porta %d occupata, agente non avviato", g_port);
    return 1;
  }
  /* interfaccia web: la porta si libera appena l'agente precedente è uscito */
  int web = -1;
  for(int attempt = 0; g_http_port > 0 && attempt < 5 && web < 0; attempt++) {
    if((web = listen_on(g_http_port)) < 0) sleep(1);
  }
  if(web >= 0) {
    pthread_t t;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    if(pthread_create(&t, &attr, http_accept_loop, (void*)(intptr_t)web)) {
      close(web);
      web = -1;
    }
    pthread_attr_destroy(&attr);
  }
  g_web_fd = web;
  bootlog("porta %d ok, web %d %s", g_port, g_http_port, web >= 0 ? "ok" : "NON disponibile");
  announce(web >= 0);
#ifndef AGENT_HOST
  /* prima volta: icona in Contenuti multimediali (vedi install_tile) */
  if(web >= 0 && !tile_present() && install_tile())
    notify("PS5 Space Explorer: icona aggiunta in Contenuti multimediali");
  /* ultimo uso della memoria kernel: da qui in poi la pipe resta staccata */
  g_kpipe = release_kernel_pipe() == 0 || release_kernel_pipe() == 0;
  bootlog("pipe kernel %s", g_kpipe ? "rilasciata" : "NON rilasciata");
  if(!g_kpipe)
    notify("PS5 Space Explorer: attenzione, pipe kernel non rilasciata. "
           "Riavvia la PS5 prima di inviare di nuovo l'agente.");
#endif
  {
    DIR *d = opendir("/");
    int e0 = d ? 0 : errno;
    if(d) closedir(d);
    struct stat st;
    bootlog("verifica: / %s (errno %d), /user %s", d ? "leggibile" : "NON leggibile", e0,
            lstat("/user", &st) ? "assente" : "presente");
  }
  bootlog("pronto");
#ifdef AGENT_HOST
  printf("listening %d\n", g_port);
  fflush(stdout);
#endif

  for(;;) {
    int fd = accept(srv, NULL, NULL);
    if(fd < 0) {
      if(errno == EINTR) continue;
      sleep(1);
      continue;
    }
    spawn_client(fd, client_thread, 600, "ERR\t16\ttroppi client\n");
  }
  return 0;
}
