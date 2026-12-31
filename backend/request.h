/* Requests from the input modules to the Decky plugin: lines written to a FIFO.
 *   open|move|close <Steam app id> <x> <y> <width> <height> <screen width> <screen height> <click age>
 * For close, only the app id matters.
 * The click age is how long ago the mouse button went down, in milliseconds, or NO_CLICK. */
#pragma once
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define SETTLE_MS 120  /* wait for the focus to settle before deciding */
#define FOLLOW_MS 250  /* wait for the text cursor to rest before reporting it */
#define FOLLOW_PX 8    /* and only report it when it moved at least this far */
#define TAP_MAX_MS 500 /* longer presses are drags or text selection */
#define NO_CLICK -1    /* it was a finger on the touchscreen, or nothing was pressed */
#define TAP_MARGIN 24  /* keep this much around the tapped point visible */

static int autokbd_debug(void)
{
  static int debug = -1;
  if (debug < 0) debug = getenv("AUTOKBD_DEBUG") != NULL;
  return debug;
}

#define DBG(...) do { if (autokbd_debug()) fprintf(stderr, "autokbd: " __VA_ARGS__); } while (0)

/* The path of a file, given relative to the folder this module was loaded from. */
static int path_from_module(char *path, size_t size, const char *name)
{
  Dl_info info;
  if (!dladdr((void *)autokbd_debug, &info)) return 0;
  const char *slash = strrchr(info.dli_fname, '/');
  int folder = slash ? (int)(slash - info.dli_fname) : 0;
  return snprintf(path, size, "%.*s/%s", folder, info.dli_fname, name) < (int)size;
}

/* A tap or another touch left no text field with the focus. */
#define SEND_CLOSE(fifo) send_request(fifo, "close", 0, 0, 0, 0, 0, 0, NO_CLICK)

/* fifo: its path relative to the folder this module was loaded from. */
static void send_request(const char *fifo, const char *kind, int x, int y, int width, int height,
                         int screen_width, int screen_height, int click_age)
{
  const char *app = getenv("SteamAppId");
  char path[PATH_MAX], line[160];
  if (!app || !*app || strlen(app) > 10 || app[strspn(app, "0123456789")] || !path_from_module(path, sizeof path, fifo)) return;
  int length = snprintf(line, sizeof line, "%s %s %d %d %d %d %d %d %d\n", kind, app,
                        x, y, width, height, screen_width, screen_height, click_age);
  DBG("%s", line);
  /* Read-write, so neither the open nor the write can block or raise SIGPIPE
   * when the plugin isn't running. */
  int fd = open(path, O_RDWR | O_NONBLOCK | O_CLOEXEC);
  struct stat st;
  if (fd < 0) return;
  if (fstat(fd, &st) == 0 && S_ISFIFO(st.st_mode) && write(fd, line, length) < 0) DBG("write failed\n");
  close(fd);
}
