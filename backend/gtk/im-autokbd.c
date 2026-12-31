/* GTK 3 input module that asks for the Steam on-screen keyboard when a tap or click
 * focuses a text field. Made for Flatpak apps in Gaming Mode, whose sandboxes lack
 * Valve's im-steam.so. It registers under the same id ("Steam"), so it is only used
 * where GTK_IM_MODULE=Steam, which SteamOS sets in Gaming Mode.
 *
 * Differences from im-steam.so:
 *  - Text entry is left to GtkIMContextSimple. im-steam.so commits characters on
 *    key release, on top of the ones Chromium inserts on key press.
 *  - A field that focuses itself (page load, window switch) doesn't open the keyboard.
 *  - Tapping a field that already has focus opens it again.
 *  - It reports where the field is, so the keyboard can stay clear of it.
 *  - When a touch or click takes the focus from the field, it asks to close the keyboard. */
#include "../request.h"
#include <math.h>
#include <gtk/gtk.h>
#include <gtk/gtkimmodule.h>
#include <gdk/gdkx.h>
#include <X11/extensions/XInput2.h>

#define PRESS_WINDOW_US 1500000 /* a focus this soon after a press is the user's */
#define TOUCH_SLOP 0.015        /* of the touch axis range; more is a swipe */
#define TOUCH_RANGE 65535.0     /* Xwayland's touch axes */

typedef struct { GtkIMContextSimple parent; } KbdContext;
typedef struct { GtkIMContextSimpleClass parent_class; } KbdContextClass;

static GType kbd_type;
static GtkIMContextClass *parent_class;
static GtkIMContext *focused;    /* not a reference: cleared on focus out and finalize */
static GdkWindow *client_window; /* weak pointer; the caret is relative to it */
static GdkRectangle caret;
static gboolean have_caret;      /* since the last press */
static gboolean requested;       /* the keyboard, for the field that has focus */
static gboolean opened;          /* for this or an earlier field, and it hasn't been closed from here */
static gboolean answered;        /* the last press doesn't open the keyboard, or not again */
static int reported_y;
static guint settle_timer, follow_timer;
static gint64 last_press;        /* a tap, or any click */
static gint64 down_at, up_at;    /* any touch or click */
static double down_x, down_y;    /* raw touch axes */
static int tap_x, tap_y;         /* on the X screen */
static gboolean moved;
static gboolean held;            /* the mouse button or a finger is down */
static gboolean touched;         /* the last press was a touch */
static gboolean focus_changed;   /* since the last press */
static int xi_opcode = -1;
static void report(const char *kind, GdkRectangle r, int click_age)
{
  Display *display = GDK_DISPLAY_XDISPLAY(gdk_display_get_default());
  int screen = DefaultScreen(display);
  send_request("requests", kind, r.x, r.y, r.width, r.height,
               DisplayWidth(display, screen), DisplayHeight(display, screen), click_age);
  reported_y = r.y;
}

static GdkRectangle caret_on_screen(void)
{
  GdkRectangle r = caret;
  if (client_window) {
    int x, y;
    gdk_window_get_origin(client_window, &x, &y);
    r.x += x;
    r.y += y;
  }
  return r;
}

static gboolean settled(gpointer data)
{
  settle_timer = 0;
  gint64 now = g_get_monotonic_time(), age = now - last_press;
  /* The keyboard takes the pointer away, and the app would never see the release. */
  if (held) return G_SOURCE_REMOVE;
  if (!focused) {
    if (opened && up_at && now - up_at < PRESS_WINDOW_US) {
      opened = FALSE;
      SEND_CLOSE("requests");
    }
    return G_SOURCE_REMOVE;
  }
  if (answered || !last_press || age >= PRESS_WINDOW_US) return G_SOURCE_REMOVE;
  answered = TRUE; /* once per press: Chromium can refocus a field several times */
  /* The tapped point is in the field for sure. The caret adds the line's height,
   * unless it's far away: then it's still the previous field's. */
  GdkRectangle r = { tap_x - 1, tap_y - TAP_MARGIN, 2, 2 * TAP_MARGIN };
  if (have_caret) {
    GdkRectangle c = caret_on_screen();
    if (abs(c.y + c.height / 2 - tap_y) < 4 * TAP_MARGIN) gdk_rectangle_union(&r, &c, &r);
  }
  requested = opened = TRUE;
  report("open", r, touched ? NO_CLICK : (int)(age / 1000));
  return G_SOURCE_REMOVE;
}

static void schedule(void)
{
  if (settle_timer) g_source_remove(settle_timer);
  settle_timer = g_timeout_add(SETTLE_MS, settled, NULL);
}

static gboolean follow(gpointer data)
{
  follow_timer = 0;
  if (focused && requested && !settle_timer) {
    GdkRectangle r = caret_on_screen();
    if (abs(r.y - reported_y) >= FOLLOW_PX) report("move", r, NO_CLICK);
  }
  return G_SOURCE_REMOVE;
}

static void touch_position(XIRawEvent *ev, double *x, double *y)
{
  double *v = ev->valuators.values;
  for (int i = 0; i < ev->valuators.mask_len * 8 && i < 2; i++)
    if (XIMaskIsSet(ev->valuators.mask, i)) *(i ? y : x) = *v++;
}

static void pressed(gint64 now, gboolean touch, int x, int y)
{
  last_press = now;
  answered = FALSE;
  held = !touch;
  touched = touch;
  focus_changed = FALSE;
  have_caret = FALSE;
  tap_x = x;
  tap_y = y;
  DBG("press at %d,%d\n", x, y);
}

/* Raw events only report presses made in this X server, so taps on Steam's own menus
 * don't get here. The end of a trackpad click that closed the keyboard does, though: the
 * keyboard closes on press, and Steam gives the rest of the click to the app. */
static GdkFilterReturn on_xevent(GdkXEvent *gxev, GdkEvent *event, gpointer data)
{
  XGenericEventCookie *c = &((XEvent *)gxev)->xcookie;
  if (c->type != GenericEvent || c->extension != xi_opcode) return GDK_FILTER_CONTINUE;
  gboolean fetched = !c->data && XGetEventData(c->display, c);
  XIRawEvent *ev = c->data;
  gint64 now = g_get_monotonic_time();
  int screen = DefaultScreen(c->display);
  if (ev) switch (c->evtype) {
    case XI_RawButtonPress:
      if (ev->detail == 1 && !(ev->flags & XIPointerEmulated)) {
        Window root, child;
        int x = 0, y = 0, wx, wy;
        unsigned int mask;
        XQueryPointer(c->display, RootWindow(c->display, screen), &root, &child, &x, &y, &wx, &wy, &mask);
        down_at = now;
        pressed(now, FALSE, x, y);
      }
      break;
    case XI_RawButtonRelease:
      if (ev->detail == 1 && !(ev->flags & XIPointerEmulated)) {
        held = FALSE;
        up_at = now;
        /* A field that got the focus with this press counts however long the press was. */
        if (!focus_changed && now - down_at >= TAP_MAX_MS * 1000) answered = TRUE;
        if (focused || opened) schedule();
      }
      break;
    case XI_RawTouchBegin:
      down_at = now; moved = FALSE; held = TRUE; touch_position(ev, &down_x, &down_y);
      break;
    case XI_RawTouchUpdate: {
      double x = down_x, y = down_y;
      touch_position(ev, &x, &y);
      if (hypot(x - down_x, y - down_y) > TOUCH_SLOP * TOUCH_RANGE) moved = TRUE;
      break;
    }
    case XI_RawTouchEnd:
      held = FALSE;
      up_at = now;
      if (moved || now - down_at >= TAP_MAX_MS * 1000) {
        answered = TRUE;
        if (opened) schedule();
      } else {
        pressed(now, TRUE, down_x / TOUCH_RANGE * DisplayWidth(c->display, screen),
                down_y / TOUCH_RANGE * DisplayHeight(c->display, screen));
        if (focused || opened) schedule();
      }
      break;
  }
  if (fetched) XFreeEventData(c->display, c);
  return GDK_FILTER_CONTINUE;
}

static void watch_presses(Display *display)
{
  int ev, err;
  if (!XQueryExtension(display, "XInputExtension", &xi_opcode, &ev, &err)) return;
  unsigned char bits[XIMaskLen(XI_LASTEVENT)] = { 0 };
  XISetMask(bits, XI_RawButtonPress);
  XISetMask(bits, XI_RawButtonRelease);
  XISetMask(bits, XI_RawTouchBegin);
  XISetMask(bits, XI_RawTouchUpdate);
  XISetMask(bits, XI_RawTouchEnd);
  /* GDK selects its own events for XIAllDevices; this mask is kept separately. */
  XIEventMask mask = { XIAllMasterDevices, sizeof bits, bits };
  XISelectEvents(display, DefaultRootWindow(display), &mask, 1);
  XFlush(display);
  gdk_window_add_filter(NULL, on_xevent, NULL);
}

static void focus_in(GtkIMContext *context)
{
  DBG("focus in\n");
  focused = context;
  focus_changed = TRUE;
  if (parent_class->focus_in) parent_class->focus_in(context);
  if (xi_opcode >= 0) schedule();
}

static void lose_focus(void)
{
  focused = NULL;
  requested = FALSE;
  if (opened) schedule(); /* unless another field gets it next */
}

static void focus_out(GtkIMContext *context)
{
  DBG("focus out\n");
  if (focused == context) lose_focus();
  if (parent_class->focus_out) parent_class->focus_out(context);
}

static void set_client_window(GtkIMContext *context, GdkWindow *window)
{
  if (window != client_window) {
    if (client_window) g_object_remove_weak_pointer(G_OBJECT(client_window), (gpointer *)&client_window);
    client_window = window;
    if (window) g_object_add_weak_pointer(G_OBJECT(window), (gpointer *)&client_window);
  }
  if (parent_class->set_client_window) parent_class->set_client_window(context, window);
}

static void set_cursor_location(GtkIMContext *context, GdkRectangle *area)
{
  if (area) {
    caret = *area;
    have_caret = TRUE;
    if (requested) {
      if (follow_timer) g_source_remove(follow_timer);
      follow_timer = g_timeout_add(FOLLOW_MS, follow, NULL);
    }
  }
  if (parent_class->set_cursor_location) parent_class->set_cursor_location(context, area);
}

static void finalize(GObject *object)
{
  if (focused == (GtkIMContext *)object) lose_focus();
  G_OBJECT_CLASS(parent_class)->finalize(object);
}

static void class_init(gpointer klass, gpointer data)
{
  GtkIMContextClass *im = GTK_IM_CONTEXT_CLASS(klass);
  parent_class = g_type_class_peek_parent(klass);
  im->focus_in = focus_in;
  im->focus_out = focus_out;
  im->set_client_window = set_client_window;
  im->set_cursor_location = set_cursor_location;
  G_OBJECT_CLASS(klass)->finalize = finalize;
}

static const GtkIMContextInfo info = { "Steam", "Steam keyboard (Auto Keyboard)", "gtk30", "", "" };
static const GtkIMContextInfo *infos[] = { &info };

G_MODULE_EXPORT void im_module_init(GTypeModule *module)
{
  static const GTypeInfo type_info = {
    sizeof(KbdContextClass), NULL, NULL, class_init, NULL, NULL, sizeof(KbdContext), 0, NULL, NULL
  };
  g_type_module_use(module); /* never unload: the X filter and timers point here */
  kbd_type = g_type_module_register_type(module, GTK_TYPE_IM_CONTEXT_SIMPLE, "AutoKbdIMContext", &type_info, 0);
  GdkDisplay *display = gdk_display_get_default();
  if (display && GDK_IS_X11_DISPLAY(display)) watch_presses(GDK_DISPLAY_XDISPLAY(display));
  DBG("loaded\n");
}

G_MODULE_EXPORT void im_module_exit(void) {}

G_MODULE_EXPORT void im_module_list(const GtkIMContextInfo ***contexts, int *n)
{
  *contexts = infos;
  *n = 1;
}

G_MODULE_EXPORT GtkIMContext *im_module_create(const gchar *id)
{
  return g_strcmp0(id, "Steam") == 0 ? g_object_new(kbd_type, NULL) : NULL;
}
