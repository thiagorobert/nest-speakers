"""The player on a speaker is closed a minute after its last sound, so that the speaker is free and quiet again.

Whoever uses the player holds the room (hold(): a shared lock, gone with its process however that ends) and sees to it that a closer runs
(ensure()): a small systemd user service for this one room. While anybody holds the room it only waits. After that it listens to the
speaker, and when nothing has played for AFTER_S it closes the player, alone in the room (the lock, exclusive). It leaves everything that
is not ours: another app, another session, something somebody else plays in the same player."""
import fcntl, json, os, subprocess, time
import cast

AFTER_S = float(os.environ.get("SPEAKER_CLOSE") or 60)
PAUSED_S = 15 * AFTER_S                                 # paused, and nobody holds it: a quarter of an hour
LOST_S = 6 * AFTER_S                                    # not reachable for this long: the player has closed itself by now (it does after 5 min)
UNIT = os.environ.get("SPEAKER_CLOSER") or "speaker-close"


class Hold:
    """The room is in use for as long as this lives. waited: the player was being closed, so what one knew of it is old."""
    def __init__(self, path, seconds=3):
        self.f, self.waited, end = open(path, "a"), False, time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                self.waited = True
                if time.monotonic() > end:
                    return                              # a closer that hangs must not keep us from speaking
                time.sleep(0.02)

    def close(self):
        self.f.close()


def alone(path):
    """The lock for one who wants the room for itself, or None: somebody uses it."""
    f = open(path, "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()


def running(path):
    """Is the closer that this file tells of alive?"""
    try:
        with open(path) as f:
            pid = int(json.load(f)["pid"])
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"closer" in f.read().split(b"\0")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ensure(me, room, path):
    """Start a closer for this room unless there is one. Call it while holding the room: a closer goes only when nobody does."""
    if AFTER_S <= 0 or running(path):
        return
    keep = {k: v for k, v in os.environ.items() if k.startswith("SPEAKER_") or k in ("HOME", "XDG_RUNTIME_DIR", "LANG")}
    try:                                                # not waited for, and out of our process group: the next stop must not hit it
        subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}-{room['id']}-{os.getpid()}",
                          "--description=Closes the idle player on a speaker", *[f"--setenv={k}={v}" for k, v in keep.items()], *[f"--property={p}" for p in os.environ.get("SPEAKER_PROPERTIES", "").split()],
                          me, "closer", room["id"]], env={**{k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass                                            # then the player closes itself, after 5 minutes


class Closer:
    def __init__(self, room, lock, note, last, debug):
        """lock, note: files; last(): what we played there last: {"url", "session"}."""
        self.room, self.lock, self.note, self.last, self.debug = room, lock, note, last, debug
        self.c, self.quiet, self.state, self.lost, self.pinged = None, None, None, None, 0.0

    def run(self):
        while not self.done():
            pass

    def leave(self, close=False):
        """The end, if nobody uses the room: True. A new user finds either our note (and we are here), or none."""
        f = alone(self.lock)
        if not f:
            return False
        try:
            if close:
                if not self.idle(fresh=True):
                    return False
                self.debug("closing the player")
                self.c.quit(self.c.app()["sessionId"], 3)
                self.c.wait(lambda: not self.c.app(), 2, "it stays")
        except cast.CastError as e:
            self.debug("not closed:", e)
            return False                                # another look, and after LOST_S that is enough
        else:
            os.unlink(self.note)
            return True
        finally:
            f.close()

    def ours(self):
        """The player, if it is the one we used, else None."""
        app, last = self.c.app(), self.last() or {}
        if not app or app.get("appId") != cast.PLAYER or last.get("session") not in (None, app.get("sessionId")):
            return None
        address = str((self.c.media.get("media") or {}).get("contentId") or "")
        busy = self.c.media.get("playerState") not in (None, "IDLE")
        return app if not busy or not address or address.startswith(last.get("url") or "-") else None

    def idle(self, fresh=False):
        if fresh:
            self.c.status()
            if self.c.app() and self.c.app().get("appId") == cast.PLAYER:
                self.c.media_status(self.c.app())
        return self.ours() and self.c.media.get("playerState") in (None, "IDLE", "PAUSED")

    def done(self):
        """One look. True: there is nothing left to do."""
        f = alone(self.lock)
        if not f:                                       # in use: whoever uses it knows best
            if self.c:
                self.c.close()
            self.c = self.quiet = self.lost = None
            time.sleep(min(1, AFTER_S / 4))
            return False
        f.close()
        try:
            if not self.c or self.c.lost or time.monotonic() - self.c.heard > 16:
                if self.c:
                    self.c.close()
                self.c = None
                self.c = cast.Cast(self.room["host"], self.room["port"], timeout=4)
                self.c.status()
                if self.c.app() and self.c.app().get("appId") == cast.PLAYER:
                    self.c.media_status(self.c.app())       # from now on it tells us by itself
                self.lost = None
        except cast.CastError as e:
            self.lost = self.lost or time.monotonic()
            self.debug("no connection:", e)
            time.sleep(min(5, AFTER_S / 4))
            return time.monotonic() - self.lost > LOST_S and self.leave()
        now, state = time.monotonic(), self.c.media.get("playerState")
        if not self.ours():
            self.debug("not ours any more")
            return self.leave()
        if state != self.state:
            self.state, self.quiet = state, None
        if state in (None, "IDLE", "PAUSED"):
            self.quiet = self.quiet or now
            if now - self.quiet > (PAUSED_S if state == "PAUSED" else AFTER_S) and self.leave(close=True):
                return True
        if now - self.pinged > 5:
            self.pinged = now
            try:
                self.c.ping()
            except cast.CastError:
                pass
        with self.c.changed:
            self.c.changed.wait(min(0.5, AFTER_S / 10))
        return False


def watch(room, lock, note, last, debug):
    """The closer itself. Two that start at once: the second goes."""
    tmp = f"{note}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump({"pid": os.getpid()}, f)
    try:
        os.link(tmp, note)
    except FileExistsError:
        if running(note):
            return
        os.replace(tmp, note)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    Closer(room, lock, note, last, debug).run()
