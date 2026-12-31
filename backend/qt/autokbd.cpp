/* Qt 6 input module that asks for the Steam on-screen keyboard when a text field is
 * tapped or clicked. In Gaming Mode SteamOS sets QT_IM_MODULE=steam, but only has a
 * module of that name for Qt 5.
 *
 * It extends Qt's platform interface, which Qt may change in any release. Built
 * against the oldest Qt it should work with, it can load in that one and all later
 * versions of Qt 6. The plugin decides how far it may go: the file "qt-allowed" holds
 * the newest minor version to run in. Any other major version is refused.
 *
 * Text entry is left to Qt's own "compose" module, which is what Qt uses when there is
 * no module for QT_IM_MODULE. */
#include "../request.h"
#include <QtCore/QElapsedTimer>
#include <QtCore/QFile>
#include <QtCore/QLibraryInfo>
#include <QtCore/QPointer>
#include <QtCore/QTimer>
#include <QtCore/QVersionNumber>
#include <QtGui/QGuiApplication>
#include <QtGui/QInputMethod>
#include <QtGui/QMouseEvent>
#include <QtGui/QScreen>
#include <QtGui/QWindow>
#include <qpa/qplatforminputcontext.h>
#include <qpa/qplatforminputcontextplugin_p.h>
#include <qpa/qplatforminputcontextfactory_p.h>
#include <memory>

struct xkb_context;

static constexpr qreal TapSlop = 16;       // farther is a swipe or a drag
static constexpr qreal TallField = 120;    // in a taller field, only the cursor's line matters

class AutoKeyboardContext : public QPlatformInputContext
{
  Q_OBJECT
public:
  AutoKeyboardContext() : m_compose(QPlatformInputContextFactory::create(QStringLiteral("compose")))
  {
    // Qt gives its keyboard settings to an object of this name only; see setXkbContext.
    setObjectName(QStringLiteral("QComposeInputContext"));
    m_settle.setSingleShot(true);
    m_settle.setInterval(SETTLE_MS);
    connect(&m_settle, &QTimer::timeout, this, &AutoKeyboardContext::touched);
    m_follow.setSingleShot(true);
    m_follow.setInterval(FOLLOW_MS);
    connect(&m_follow, &QTimer::timeout, this, &AutoKeyboardContext::follow);
    qApp->installEventFilter(this);
    DBG("loaded in Qt %s, compose: %s\n", qVersion(), m_compose ? "yes" : "no");
  }

  bool isValid() const override { return true; }
  bool filterEvent(const QEvent *event) override { return m_compose && m_compose->filterEvent(event); }
  void reset() override { if (m_compose) m_compose->reset(); }
  void commit() override { if (m_compose) m_compose->commit(); }

  /* The compose module needs this for dead keys, and only the active module gets it. */
  Q_INVOKABLE void setXkbContext(struct xkb_context *context)
  {
    if (m_compose) QMetaObject::invokeMethod(m_compose.get(), "setXkbContext", Qt::DirectConnection, Q_ARG(struct xkb_context *, context));
  }

  void update(Qt::InputMethodQueries queries) override
  {
    if (m_compose) m_compose->update(queries);
    if (m_requested && (queries & Qt::ImCursorRectangle)) m_follow.start();
  }

  void setFocusObject(QObject *object) override
  {
    if (m_compose) m_compose->setFocusObject(object);
    if (object != m_field) m_requested = false;
  }

  /* Installed on the application, so this sees every event before its receiver does. */
  bool eventFilter(QObject *receiver, QEvent *event) override
  {
    switch (event->type()) {
      case QEvent::MouseButtonPress:
      case QEvent::MouseButtonDblClick:
        if (static_cast<QMouseEvent *>(event)->button() != Qt::LeftButton) break;
        if (receiver->isWindowType()) press(receiver, static_cast<QMouseEvent *>(event)->position(), isTouch(static_cast<QMouseEvent *>(event)));
        else if (m_down && !m_widget && receiver->isWidgetType()) m_widget = receiver;
        break;
      case QEvent::TouchBegin:
        if (receiver->isWindowType()) press(receiver, static_cast<QTouchEvent *>(event)->points().first().position(), true);
        break;
      case QEvent::MouseMove:
        if (receiver->isWindowType()) moved(static_cast<QMouseEvent *>(event)->position());
        break;
      case QEvent::TouchUpdate:
        if (receiver->isWindowType()) moved(static_cast<QTouchEvent *>(event)->points().first().position());
        break;
      case QEvent::MouseButtonRelease:
      case QEvent::TouchEnd:
        if (receiver->isWindowType() && m_down) {
          m_down = false;
          if (m_since.elapsed() >= TAP_MAX_MS) m_tap = false;
          if (m_tap || m_opened) m_settle.start();
        }
        break;
      default:
        break;
    }
    return false;
  }

private:
  /* Qt turns a touch that nothing handled into a mouse click. */
  static bool isTouch(const QMouseEvent *event)
  {
    return event->source() != Qt::MouseEventNotSynthesized || event->deviceType() == QInputDevice::DeviceType::TouchScreen;
  }

  void press(QObject *window, QPointF at, bool touch)
  {
    m_touch = touch;
    m_window = static_cast<QWindow *>(window);
    m_at = at;
    m_widget = nullptr;
    m_down = m_tap = true;
    m_since.start();
    m_settle.stop();
  }

  void moved(QPointF to)
  {
    if (m_down && (to - m_at).manhattanLength() > TapSlop) m_tap = false;
  }

  void touched()
  {
    if (!m_window || QGuiApplication::focusWindow() != m_window) return;
    if (!inputMethodAccepted()) {
      if (m_opened) SEND_CLOSE("../../requests");
      m_opened = false;
      return;
    }
    if (!m_tap) return;
    // The arrows of these are part of the field, but aren't for typing.
    if (m_widget && (m_widget->inherits("QAbstractSpinBox") || m_widget->inherits("QComboBox"))) return;
    const int age = m_touch ? NO_CLICK : int(m_since.elapsed());
    const QRectF field = inputItemRectangle();
    if (!field.isEmpty() && !field.contains(m_at)) return; // it only kept the focus
    m_field = QGuiApplication::focusObject();
    m_requested = m_opened = true;
    if (!field.isEmpty() && field.height() <= TallField) report("open", field, age);
    else if (const QRectF cursor = cursorRectangle(); cursor.height() > 0) report("open", cursor, age);
    else report("open", QRectF(m_at.x() - 1, m_at.y() - TAP_MARGIN, 2, 2 * TAP_MARGIN), age);
  }

  void follow()
  {
    if (!m_requested || !m_window || inputItemRectangle().height() <= TallField) return;
    const QRectF cursor = cursorRectangle();
    if (cursor.height() > 0 && qAbs(onScreen(cursor).y() - m_reportedY) >= FOLLOW_PX) report("move", cursor, NO_CLICK);
  }

  /* From the window's coordinates to the X screen's pixels. */
  QRectF onScreen(const QRectF &rect) const
  {
    const qreal scale = m_window->devicePixelRatio();
    const QPointF origin = m_window->mapToGlobal(rect.topLeft()) - m_window->screen()->geometry().topLeft();
    return QRectF(origin * scale, rect.size() * scale);
  }

  void report(const char *kind, const QRectF &rect, int clickAge)
  {
    if (QGuiApplication::platformName() != QLatin1String("xcb")) return;
    const QRect r = onScreen(rect).toAlignedRect();
    const QSizeF screen = QSizeF(m_window->screen()->size()) * m_window->devicePixelRatio();
    m_reportedY = r.y();
    send_request("../../requests", kind, r.x(), r.y(), r.width(), r.height(),
                 qRound(screen.width()), qRound(screen.height()), clickAge);
  }

  std::unique_ptr<QPlatformInputContext> m_compose;
  QTimer m_settle, m_follow;
  QElapsedTimer m_since;
  QPointer<QWindow> m_window; // of the last press
  QPointer<QObject> m_widget; // that received it, in apps built with widgets
  QPointer<QObject> m_field;  // the keyboard was requested for
  QPointF m_at;
  int m_reportedY = 0;
  bool m_down = false, m_touch = false;
  bool m_tap = false;       // not a drag or a long press
  bool m_requested = false; // the keyboard, for the field that has the focus
  bool m_opened = false;    // for this or an earlier one, and it hasn't been closed from here
};

/* Checked here too because an app can move to a newer Qt while the plugin isn't looking. */
static bool allowed()
{
  const QVersionNumber qt = QLibraryInfo::version();
  char path[PATH_MAX];
  if (qt.majorVersion() != QT_VERSION_MAJOR || !path_from_module(path, sizeof path, "../../qt-allowed")) return false;
  QFile file(QFile::decodeName(path));
  const int newest = file.open(QIODevice::ReadOnly) ? file.readAll().trimmed().toInt() : 0;
  if (qt.minorVersion() > newest) DBG("not allowed in Qt %s, only up to 6.%d\n", qVersion(), newest);
  return qt.minorVersion() <= newest;
}

class AutoKeyboardPlugin : public QPlatformInputContextPlugin
{
  Q_OBJECT
  Q_PLUGIN_METADATA(IID QPlatformInputContextFactoryInterface_iid FILE "steam.json")
public:
  QPlatformInputContext *create(const QString &key, const QStringList &) override
  {
    if (key.compare(QLatin1String("steam"), Qt::CaseInsensitive) != 0) return nullptr;
    return allowed() ? new AutoKeyboardContext : nullptr; // without it, Qt falls back to "compose"
  }
};

#include "autokbd.moc"
