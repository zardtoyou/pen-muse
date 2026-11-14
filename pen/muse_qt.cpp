#include <QApplication>
#include <QWidget>
#include <QPainter>
#include <QFontDatabase>
#include <QFontMetrics>
#include <QPixmap>
#include <QPainterPath>
#include <QPen>
#include <QMouseEvent>
#include <QTimerEvent>
#include <QJsonDocument>
#include <QJsonObject>
#include <QString>
#include <mutex>
#include <thread>
#include <atomic>
#include <cstring>
#include <sys/stat.h>
#include <cstdlib>
#include <cstdio>
#include <cstdlib>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <signal.h>
#include <netinet/in.h>
#include <arpa/inet.h>

static const char *BRIDGE_IP = "192.168.1.100";  // 改成你電腦在局域網的 IP（跑 bridge.py 的那台）
static const int BRIDGE_PORT = 18765;

struct StateBuf {
    char status[128];
    char heard[512];
    char reply[1024];
    unsigned long seq;
};
static StateBuf g_sb;
static std::mutex g_mu;
static char g_krfam[64] = "";
static std::atomic<bool> g_paused(false);
static std::atomic<bool> g_quit(false);

static void buf_copy(char *dst, size_t cap, const char *src) {
    if (!src) return;
    size_t n = strlen(src);
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = 0;
}

static void set_state(const char *status, const char *heard, const char *reply) {
    std::lock_guard<std::mutex> lk(g_mu);
    if (status) buf_copy(g_sb.status, sizeof g_sb.status, status);
    if (heard) buf_copy(g_sb.heard, sizeof g_sb.heard, heard);
    if (reply) buf_copy(g_sb.reply, sizeof g_sb.reply, reply);
    g_sb.seq++;
}

static bool read_file(const char *path, QByteArray &out) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return false;
    char buf[8192]; ssize_t n;
    while ((n = read(fd, buf, sizeof buf)) > 0) out.append(buf, (int)n);
    close(fd);
    return n == 0;
}

static void wlog(const char *msg);

static bool http_post(const char *path, const QByteArray &body, QByteArray &resp) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) return false;
    struct sockaddr_in a; memset(&a, 0, sizeof a);
    a.sin_family = AF_INET; a.sin_port = htons(BRIDGE_PORT);
    inet_pton(AF_INET, BRIDGE_IP, &a.sin_addr);
    struct timeval tv{45, 0};
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    if (connect(s, (struct sockaddr *)&a, sizeof a) < 0) { close(s); return false; }
    char hdr[512];
    int hl = snprintf(hdr, sizeof hdr,
        "POST %s HTTP/1.1\r\nHost: %s\r\nContent-Type: audio/wav\r\nContent-Length: %d\r\nConnection: close\r\n\r\n",
        path, BRIDGE_IP, (int)body.size());
    if (send(s, hdr, hl, MSG_NOSIGNAL) < 0) { close(s); return false; }
    const char *p = body.constData(); int left = body.size();
    while (left > 0) { ssize_t w = send(s, p, left, MSG_NOSIGNAL); if (w <= 0) { close(s); return false; } p += w; left -= (int)w; }
    char buf[8192]; ssize_t n;
    QByteArray raw;
    while ((n = recv(s, buf, sizeof buf, 0)) > 0) raw.append(buf, (int)n);
    close(s);
    int sep = raw.indexOf("\r\n\r\n");
    if (sep < 0) return false;
    resp = raw.mid(sep + 4);
    return true;
}

static bool http_get_to_file(const char *path, const char *outpath) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) return false;
    struct sockaddr_in a; memset(&a, 0, sizeof a);
    a.sin_family = AF_INET; a.sin_port = htons(18766);
    inet_pton(AF_INET, BRIDGE_IP, &a.sin_addr);
    struct timeval tv{15, 0};
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    if (connect(s, (struct sockaddr *)&a, sizeof a) < 0) { close(s); return false; }
    char req[256];
    int rl = snprintf(req, sizeof req, "GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n", path, BRIDGE_IP);
    if (send(s, req, rl, MSG_NOSIGNAL) < 0) { close(s); return false; }
    int ofd = open(outpath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (ofd < 0) { close(s); return false; }
    char buf[8192]; ssize_t n; bool body = false; QByteArray head;
    while ((n = recv(s, buf, sizeof buf, 0)) > 0) {
        if (!body) {
            head.append(buf, (int)n);
            int sep = head.indexOf("\r\n\r\n");
            if (sep < 0) continue;
            body = true;
            if (head.size() > sep + 4) write(ofd, head.constData() + sep + 4, head.size() - sep - 4);
        } else {
            write(ofd, buf, (size_t)n);
        }
    }
    close(ofd); close(s);
    { long expected = -1;
      const char *cl = strstr(head.constData(), "Content-Length:");
      if (cl) { const char *p = cl + 15; long v = 0; while (*p >= '0' && *p <= '9') { v = v * 10 + (*p - '0'); p++; } expected = v; }
      long got = -1; { FILE *sf = fopen(outpath, "rb"); if (sf) { if (fseek(sf, 0, SEEK_END) == 0) got = ftell(sf); fclose(sf); } }
      char lb[96]; snprintf(lb, sizeof lb, "fetch bytes got=%ld want=%ld", got, expected); wlog(lb);
      if (expected > 0 && got != expected) return false; }
    return body;
}

static void set_volume() {
    system("amixer sset \"DAC volume\" 95% >/dev/null 2>&1");
    system("amixer sset \"Headphone\" 100% >/dev/null 2>&1");
}

static void wlog(const char *msg) {
    int fd = open("/tmp/qt-worker.log", O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) { char tb[32]; int tl = snprintf(tb, sizeof tb, "[%ld] ", (long)time(nullptr));
        write(fd, tb, tl); write(fd, msg, strlen(msg)); write(fd, "\n", 1); close(fd); }
}

static bool g_wasActive = false;
static void worker() {
    wlog("worker start");
    int cycle = 0;
    while (!g_quit.load()) {
        if (g_paused.load()) { usleep(300000); continue; }
        cycle++;
        system("arecord -q -d 3 -r 16000 -f S16_LE -c 1 /tmp/qt-chunk.wav >/dev/null 2>&1 & echo $! > /tmp/qt-arec.pid; sleep 3.6; kill $(cat /tmp/qt-arec.pid) 2>/dev/null; sleep 0.2; kill -9 $(cat /tmp/qt-arec.pid) 2>/dev/null; true");
        wlog("record returned");
        if (g_paused.load() || g_quit.load()) continue;
        QByteArray wav;
        if (!read_file("/tmp/qt-chunk.wav", wav) || wav.size() < 2000) { wlog("chunk read fail"); continue; }
        { char b[64]; snprintf(b, sizeof b, "cycle %d wav %d", cycle, (int)wav.size()); wlog(b); }
        if (g_wasActive) set_state("諗緊…", nullptr, nullptr);
        QByteArray resp;
        if (!http_post("/coach_chunk2", wav, resp)) { wlog("post fail");
            set_state("聆聽中…叫我 Muse", nullptr, nullptr);
            usleep(500000);
            continue;
        }
        wlog("post ok");
        QJsonObject o = QJsonDocument::fromJson(resp).object();
        QString heard = o.value("heard").toString();
        QString reply = o.value("reply").toString();
        bool play = o.value("play").toBool();
        QString mode = o.value("mode").toString();
        QByteArray heardU = heard.toUtf8();
        QByteArray replyU = reply.toUtf8();
        if (play) { char pb[80]; snprintf(pb, sizeof pb, "play branch: heard %d chars", (int)heard.size()); wlog(pb); }
        if (play) {
            set_state("答緊你", heardU.constData(), replyU.constData());
            bool fok = http_get_to_file("/coach_reply.wav", "/tmp/qt-tts.wav");
            if (!fok) { wlog("fetch retry"); fok = http_get_to_file("/coach_reply.wav", "/tmp/qt-tts.wav"); }
            { char fb[64]; snprintf(fb, sizeof fb, "fetch %s", fok ? "OK" : "FAIL"); wlog(fb); }
            if (fok) {
                set_volume();
                QByteArray tw;
                double dur = 3.0;
                if (read_file("/tmp/qt-tts.wav", tw) && tw.size() > 44)
                    dur = (tw.size() - 44) / 44100.0 + 1.5;
                { char db[64]; snprintf(db, sizeof db, "playing dur %.1f size %d", dur, (int)tw.size()); wlog(db); }
                char pc[512];
                snprintf(pc, sizeof pc,
                    "aplay -q /tmp/qt-tts.wav >/dev/null 2>&1 & echo $! > /tmp/qt-aplay.pid; sleep %.1f; kill $(cat /tmp/qt-aplay.pid) 2>/dev/null; sleep 0.2; kill -9 $(cat /tmp/qt-aplay.pid) 2>/dev/null; true", dur);
                system(pc);
            }
        }
        g_wasActive = (mode == "active");
        if (mode == "active")
            set_state("我喺度，講啦", heardU.constData(), replyU.constData());
        else
            set_state("聆聽中…叫我 Muse", heardU.constData(), replyU.constData());
    }
}

class W : public QWidget {
public:
    long lastSeq = -1;
    QPixmap alpaca;
    QPixmap shell;
    W() {
        bool ok = alpaca.load(QString::fromUtf8("/iflytek/app/translator/alpaca.png"));
        wlog(ok ? "alpaca loaded" : "alpaca MISSING");
        bool ok2 = shell.load(QString::fromUtf8("/iflytek/app/translator/shell.png"));
        wlog(ok2 ? "shell loaded" : "shell MISSING");
        startTimer(200);
    }
protected:
    int drawWrapped(QPainter &p, int x, int y, int w, int h, const QString &text, int px) {
        QString krFam = g_krfam[0] ? QString::fromUtf8(g_krfam) : QString::fromUtf8("Noto Sans CJK SC");
        int cy = y;
        const QStringList lines = text.split(QChar('\n'));
        for (const QString &line : lines) {
            bool hasKr = false;
            for (QChar c : line) { ushort u = c.unicode(); if ((u >= 0xAC00 && u <= 0xD7A3) || (u >= 0x1100 && u <= 0x11FF) || (u >= 0x3130 && u <= 0x318F)) { hasKr = true; break; } }
            QFont f(hasKr ? krFam : QString::fromUtf8("Noto Sans CJK SC"));
            f.setPixelSize(px);
            p.setFont(f);
            QFontMetrics fm(f);
            QRect br = fm.boundingRect(QRect(0, 0, w, 10000), Qt::TextWordWrap, line.isEmpty() ? QString::fromUtf8(" ") : line);
            if (cy + br.height() > y + h) break;
            p.drawText(QRect(x, cy, w, br.height()), Qt::TextWordWrap | Qt::AlignLeft | Qt::AlignTop, line);
            cy += br.height() + 2;
        }
        return cy;
    }
    void paintEvent(QPaintEvent *) override {
        char sbuf[128], hbuf[512], rbuf[1024];
        { std::lock_guard<std::mutex> lk(g_mu);
          buf_copy(sbuf, sizeof sbuf, g_sb.status);
          buf_copy(hbuf, sizeof hbuf, g_sb.heard);
          buf_copy(rbuf, sizeof rbuf, g_sb.reply); }
        QString statusS = sbuf[0] ? QString::fromUtf8(sbuf) : QString::fromUtf8("聆聽中…叫我 Muse");
        QString heardS = QString::fromUtf8(hbuf);
        QString replyS = QString::fromUtf8(rbuf);
        QPainter p(this);
        p.fillRect(rect(), QColor(10, 10, 14));
        // Combined screen v2 (2026-11-14): same elements, rebalanced so
        // the coach reply gets the tall block; Korean lines are drawn
        // with the bundled Hangul font (pen's SC font has no Hangul).
        const int OX = 118, VW = 244;
        auto mkfont = [](int px, bool bold) { QFont f("Noto Sans CJK SC"); f.setPixelSize(px); f.setBold(bold); return f; };
        if (!shell.isNull()) {
            QRect sr(OX, 12, VW, 170);
            double ta = (double)sr.width() / sr.height();
            double sa = (double)shell.width() / shell.height();
            QRectF src;
            if (sa > ta) { double w = shell.height() * ta; src = QRectF((shell.width() - w) / 2, 0, w, shell.height()); }
            else { double h = shell.width() / ta; src = QRectF(0, (shell.height() - h) / 2, shell.width(), h); }
            QPainterPath clip;
            clip.addRoundedRect(sr, 18, 18);
            p.save();
            p.setClipPath(clip);
            p.drawPixmap(QRectF(sr), shell, src);
            p.restore();
            p.setPen(QPen(QColor(110, 190, 220), 2));
            p.drawRoundedRect(sr, 18, 18);
        }
        p.setPen(QColor(240, 251, 255));
        p.setFont(mkfont(33, true));
        p.drawText(QRect(0, 190, 480, 44), Qt::AlignCenter | Qt::AlignVCenter, "This is muse.");
        if (!alpaca.isNull()) {
            int asz = 120;
            QRect ar(240 - asz / 2, 242, asz, asz);
            QPainterPath clip;
            clip.addRoundedRect(ar, 22, 22);
            p.save();
            p.setClipPath(clip);
            p.drawPixmap(ar, alpaca);
            p.restore();
            p.setPen(QPen(QColor(255, 210, 106), 3));
            p.drawRoundedRect(ar, 22, 22);
        }
        p.setPen(QColor(140, 220, 160));
        p.setFont(mkfont(24, true));
        QString status = g_paused.load() ? QString::fromUtf8("已暫停 · 㩒屏繼續") : statusS;
        p.drawText(QRect(OX + 2, 374, VW - 4, 36), Qt::AlignLeft | Qt::AlignVCenter, status);
        p.setPen(QColor(170, 170, 180));
        p.setFont(mkfont(22, false));
        p.drawText(QRect(OX + 2, 418, VW - 4, 28), Qt::AlignLeft | Qt::AlignVCenter, QString::fromUtf8("你講："));
        p.setPen(Qt::white);
        drawWrapped(p, OX + 2, 448, VW - 4, 62, heardS, 25);
        p.setPen(QColor(170, 170, 180));
        p.setFont(mkfont(22, false));
        p.drawText(QRect(OX + 2, 522, VW - 4, 28), Qt::AlignLeft | Qt::AlignVCenter, QString::fromUtf8("教練："));
        p.setPen(Qt::white);
        drawWrapped(p, OX + 2, 552, VW - 4, 396, replyS, 25);
    }
    void mousePressEvent(QMouseEvent *) override {
        g_paused.store(!g_paused.load());
        update();
    }
    void timerEvent(QTimerEvent *) override {
        unsigned long s;
        { std::lock_guard<std::mutex> lk(g_mu); s = g_sb.seq; }
        if ((long)s != lastSeq || g_paused.load()) { lastSeq = (long)s; update(); }
    }
};

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    wlog("main start");
    QApplication app(argc, argv);
    { int fid = QFontDatabase::addApplicationFont(QString::fromUtf8("/iflytek/app/translator/hangul.otf"));
      if (fid >= 0) { QStringList fams = QFontDatabase::applicationFontFamilies(fid);
                     if (!fams.isEmpty()) { QByteArray b = fams.at(0).toUtf8();
                         size_t n = b.size() < (int)sizeof(g_krfam) - 1 ? b.size() : sizeof(g_krfam) - 1;
                         memcpy(g_krfam, b.constData(), n); g_krfam[n] = 0; } }
      wlog(g_krfam[0] ? "hangul font ok" : "hangul font FAIL"); }
    wlog("qapp created");
    std::thread th(worker);
    W w;
    w.showFullScreen();
    int rc = app.exec();
    g_quit.store(true);
    if (th.joinable()) th.join();
    return rc;
}
