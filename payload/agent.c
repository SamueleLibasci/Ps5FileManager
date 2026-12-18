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
#  include <ps5/kernel.h>
#  include <ps5/payload.h>
#endif

#define AGENT_VERSION "1.0.2"
#define AGENT_PROTO   1
#define AGENT_PORT    9314
#define MAX_CLIENTS   16
#define MAX_LINE      65536
#define PBUF          4096           /* lunghezza massima di un percorso */
#define MAX_DEPTH     64
#define MAX_READ      (64u * 1024u * 1024u)
#define MAX_ERR_LINES 50

static char g_root[PBUF] = "";       /* solo test su PC: radice finta */
static int  g_fakedev = 0;           /* solo test: dischi diversi = EXDEV */
static int  g_port = AGENT_PORT;
static int  g_clients = 0;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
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
    n = 0;
  }
  send_ok(c);
  for(int i = 0; i < n; i++) {
    out_statfs(c, &mnt[i]);
  }
  for(int i = 0; cand[i]; i++) {
    struct statfs sf;
    int seen = 0;
    if(statfs(cand[i], &sf)) continue;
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
  DIR *d = opendir(s->real);
  if(!d) {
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
    notify("PS5 Space Explorer: agente chiuso");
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
#include <sys/sysctl.h>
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
      if(pid != me && !strncmp(tdname, "ps5space-agent", 15)) {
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

static void
announce(void) {
  struct ifaddrs *ifa = NULL, *i;
  char ip[INET_ADDRSTRLEN];
  int shown = 0;
  if(getifaddrs(&ifa) == 0) {
    for(i = ifa; i; i = i->ifa_next) {
      if(!i->ifa_addr || i->ifa_addr->sa_family != AF_INET) continue;
      if(!strncmp(i->ifa_name, "lo", 2)) continue;
      inet_ntop(AF_INET, &((struct sockaddr_in*)i->ifa_addr)->sin_addr, ip, sizeof ip);
      if(!strncmp(ip, "0.", 2)) continue;
      notify("PS5 Space Explorer: agente attivo su %s:%d", ip, g_port);
      shown = 1;
    }
    freeifaddrs(ifa);
  }
  if(!shown) notify("PS5 Space Explorer: agente attivo sulla porta %d", g_port);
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
    } else if(!strcmp(argv[i], "--fake-devices")) {
      g_fakedev = 1;
    }
  }

#ifndef AGENT_HOST
  syscall(SYS_thr_set_name, -1, "ps5space-agent");
  /* stessi privilegi usati da ftpsrv per leggere tutto il filesystem */
  kernel_set_ucred_authid(getpid(), 0x4801000000000013L);
  /* ultimo uso della memoria kernel: da qui in poi la pipe resta staccata */
  g_kpipe = release_kernel_pipe() == 0 || release_kernel_pipe() == 0;
  if(!g_kpipe)
    notify("PS5 Space Explorer: attenzione, pipe kernel non rilasciata. "
           "Riavvia la PS5 prima di inviare di nuovo l'agente.");
#else
  g_kpipe = 1;
#endif
  signal(SIGPIPE, SIG_IGN);

  int srv = -1;
  for(int attempt = 0; attempt < 6; attempt++) {
    srv = socket(AF_INET, SOCK_STREAM, 0);
    if(srv < 0) return 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &(int){1}, sizeof(int));
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons((uint16_t)g_port);
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    if(!bind(srv, (struct sockaddr*)&a, sizeof a) && !listen(srv, 16)) {
      break;
    }
    close(srv);
    srv = -1;
    if(attempt == 0) ask_previous_to_quit();
#ifndef AGENT_HOST
    if(attempt == 2) kill_previous();
#endif
    sleep(1);
  }
  if(srv < 0) {
    notify("PS5 Space Explorer: porta %d occupata, agente non avviato", g_port);
    return 1;
  }
  announce();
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
    pthread_mutex_lock(&g_lock);
    int full = g_clients >= MAX_CLIENTS;
    if(!full) g_clients++;
    pthread_mutex_unlock(&g_lock);
    if(full) {
      (void)!send(fd, "ERR\t16\ttroppi client\n", 21, 0);
      close(fd);
      continue;
    }
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &(int){1}, sizeof(int));
    struct timeval tv = {600, 0};      /* 10 minuti senza comandi: chiude */
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    struct timeval stv = {120, 0};     /* PC sparito durante un invio */
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof stv);
    setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &(int){1}, sizeof(int));
    client_t *c = calloc(1, sizeof *c);
    if(!c) {
      close(fd);
      pthread_mutex_lock(&g_lock);
      g_clients--;
      pthread_mutex_unlock(&g_lock);
      continue;
    }
    c->fd = fd;
    pthread_t t;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 1024 * 1024);
    if(pthread_create(&t, &attr, client_thread, c)) {
      close(fd);
      free(c);
      pthread_mutex_lock(&g_lock);
      g_clients--;
      pthread_mutex_unlock(&g_lock);
    }
    pthread_attr_destroy(&attr);
  }
  return 0;
}
