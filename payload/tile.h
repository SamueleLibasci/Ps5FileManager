/*
 * tile.h: file dell'icona "PS5 Space Explorer" in Contenuti multimediali,
 * condivisi da agent.c (che la crea da solo la prima volta) e icona.c.
 * /user/app/SPEX00001/sce_sys con param.json (applicationCategoryType 65536,
 * deeplinkUri http://127.0.0.1:PORTA/) e icon0.png, come BFpilot.
 * Richiede g_root e PBUF definiti prima dell'include.
 */
#ifndef PS5SPACE_TILE_H
#define PS5SPACE_TILE_H

#include "icon.h"

#define TILE_TITLE_ID "SPEX00001"

static int __attribute__((unused))
tile_write_whole(const char *path, const void *data, size_t len) {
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

static int __attribute__((unused))
tile_mkdir_ok(const char *path) {
  if(!mkdir(path, 0755)) return 0;
  int err = errno;
  struct stat st;
  if(err == EEXIST && !lstat(path, &st) && S_ISDIR(st.st_mode)) return 0;
  return err ? -err : -ENOTDIR;
}

/* cartella dell'icona; 0 o errno negativo */
static int __attribute__((unused))
tile_write_files(int port) {
  char app[PBUF], dir[PBUF], sys[PBUF], param[PBUF], icon[PBUF];
  char json[512];
  int jl = snprintf(json, sizeof json,
                    "{\n"
                    "  \"applicationCategoryType\": 65536,\n"
                    "  \"titleId\": \"" TILE_TITLE_ID "\",\n"
                    "  \"deeplinkUri\": \"http://127.0.0.1:%d/\",\n"
                    "  \"localizedParameters\": {\n"
                    "    \"defaultLanguage\": \"en-US\",\n"
                    "    \"en-US\": {\n"
                    "      \"titleName\": \"PS5 Space Explorer\"\n"
                    "    }\n"
                    "  }\n"
                    "}\n", port);
  if(jl <= 0 || jl >= (int)sizeof json) return -EINVAL;
  snprintf(app, sizeof app, "%s/user/app", g_root);
  snprintf(dir, sizeof dir, "%s/" TILE_TITLE_ID, app);
  snprintf(sys, sizeof sys, "%s/sce_sys", dir);
  snprintf(param, sizeof param, "%s/param.json", sys);
  snprintf(icon, sizeof icon, "%s/icon0.png", sys);
  int rc = tile_mkdir_ok(app);
  if(!rc) rc = tile_mkdir_ok(dir);
  if(!rc) rc = tile_mkdir_ok(sys);
  if(!rc) rc = tile_write_whole(param, json, (size_t)jl);
  if(!rc) rc = tile_write_whole(icon, TILE_ICON0, TILE_ICON0_LEN);
  return rc;
}

#endif
