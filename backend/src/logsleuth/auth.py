"""Sign-in endpoints: login, logout and "who am I".

The browser holds a random session token in a cookie that scripts can't read and other
sites can't send. Every change also needs a second value in a header (CSRF protection).
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from math import ceil
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from logsleuth import accounts, audit
from logsleuth.access import Action, can

COOKIE = "logsleuth_session"
CSRF_HEADER = "X-CSRF-Token"
router = APIRouter(prefix="/auth", tags=["auth"])


class Throttle:
    """Makes repeated wrong passwords wait longer and longer.

    Counted per address and account together, so a stranger can't lock the owner out from
    another address, and more loosely per address, against trying many accounts.
    Kept in memory: a restart forgets it, which is fine for one server process.
    """
    FREE, FREE_PER_ADDRESS = 5, 20
    FIRST_WAIT, MAX_WAIT, FORGET = 30, 15 * 60, 3600
    MAX_ENTRIES = 10_000

    def __init__(self) -> None:
        self._tries: dict[tuple, tuple[int, float]] = {}  # key -> (tries, time of the last)
        self._lock = threading.Lock()

    @staticmethod
    def _keys(address: str, email: str) -> list[tuple[tuple, int]]:
        return [((address, email.strip().lower()[:254]), Throttle.FREE),
                ((address,), Throttle.FREE_PER_ADDRESS)]

    def start(self, address: str, email: str) -> int:
        """Count a try before checking it. Returns the seconds to wait, 0 if allowed.

        Counting first means many tries sent at the same moment are limited too.
        """
        now = time.monotonic()
        with self._lock:
            wait, counts = 0.0, []
            for key, free in self._keys(address, email):
                tries, last = self._tries.get(key, (0, now))
                if now - last > self.FORGET:
                    tries = 0
                if tries >= free:
                    pause = min(self.FIRST_WAIT * 2 ** min(tries - free, 20), self.MAX_WAIT)
                    wait = max(wait, last + pause - now)
                counts.append((key, tries + 1))
            if wait > 0:
                return ceil(wait)
            for key, tries in counts:
                self._tries.pop(key, None)  # so the newest is always last
                self._tries[key] = (tries, now)
            while len(self._tries) > self.MAX_ENTRIES:
                del self._tries[next(iter(self._tries))]
            return 0

    def succeeded(self, address: str, email: str) -> None:
        """Forget the wrong tries for this account, and don't count this one."""
        account, everyone = (key for key, _ in self._keys(address, email))
        with self._lock:
            self._tries.pop(account, None)
            if everyone in self._tries:
                tries, last = self._tries[everyone]
                self._tries[everyone] = (max(tries - 1, 0), last)


throttle = Throttle()


def _address(request: Request) -> str:
    # Anyone can send this header, so it counts only when our own proxy sets it.
    if os.environ.get("LOGSLEUTH_BEHIND_PROXY") == "1" and "x-real-ip" in request.headers:
        return request.headers["x-real-ip"]
    return request.client.host if request.client else ""


@dataclass(frozen=True)
class Session:
    token: str
    user: accounts.User


def optional_session(request: Request) -> Session | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    with closing(accounts.connect()) as con:
        user = accounts.session_user(con, token)
    return Session(token, user) if user else None


def require_session(request: Request,
                    session: Annotated[Session | None, Depends(optional_session)]) -> Session:
    """For every endpoint that needs a login. Anything but reading needs the CSRF header too."""
    if session is None:
        raise HTTPException(status_code=401, detail="Please sign in.")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get(CSRF_HEADER, "")
        if not hmac.compare_digest(sent.encode(), accounts.csrf_token(session.token).encode()):
            raise HTTPException(status_code=403,
                                detail="This request didn't come from the LogSleuth page. "
                                       "Reload the page and try again.")
    return session


# The only endpoints that work without a login. Everything else is closed by default.
OPEN = {"/health", "/auth/login", "/auth/session"}


def require_login(request: Request,
                  session: Annotated[Session | None, Depends(optional_session)]) -> None:
    """Runs before every endpoint of the app, so a new one can't be left open by mistake."""
    if request.scope["route"].path not in OPEN:
        require_session(request, session)


def allowed(action: Action):
    """For endpoints under /projects/{project}: gives the project's name if this is allowed."""
    def check(project: str, session: Annotated[Session, Depends(require_session)]) -> str:
        with closing(accounts.connect()) as con:
            if can(con, session.user, action, project):
                return project
        # The same answer whether it exists or not, so names of other projects stay private.
        raise HTTPException(status_code=404, detail="There is no such project, or you don't "
                                                    "have access to it.")
    return check


class LoginIn(BaseModel):
    email: str
    password: str


class ProjectOut(BaseModel):
    name: str
    role: str


class SessionOut(BaseModel):
    """What the page needs to know to show itself, or the login form."""
    email: str | None = None
    is_owner: bool = False
    csrf_token: str | None = None
    projects: list[ProjectOut] = []
    needs_owner: bool = False  # nobody can sign in yet: `logsleuth create-owner` comes first


def _describe(con, token: str, user: accounts.User) -> SessionOut:
    return SessionOut(email=user.email, is_owner=user.is_owner,
                      csrf_token=accounts.csrf_token(token),
                      projects=[ProjectOut(name=name, role=role)
                                for name, role in accounts.projects_of(con, user)])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/session", response_model=SessionOut, dependencies=[Depends(_no_store)])
def current_session(session: Annotated[Session | None, Depends(optional_session)]):
    """Who is signed in. Works without a login, so the page can decide what to show."""
    with closing(accounts.connect()) as con:
        if session:
            return _describe(con, session.token, session.user)
        return SessionOut(needs_owner=not accounts.has_owner(con))


@router.post("/login", response_model=SessionOut, dependencies=[Depends(_no_store)])
def login(body: LoginIn, request: Request, response: Response):
    """Sign in with email and password."""
    address = _address(request)
    if wait := throttle.start(address, body.email):
        raise HTTPException(status_code=429, headers={"Retry-After": str(wait)},
                            detail=f"Too many attempts. Try again in {wait} seconds.")
    with closing(accounts.connect()) as con:
        user = accounts.check_login(con, body.email, body.password)
        if user is None:
            # What was typed isn't kept if it is no account: it could be a password.
            typed = body.email.strip().lower()
            audit.record(con, typed if accounts.has_account(con, typed) else "unknown account",
                         "login_failed")
            # The same answer for an unknown email, so nobody can find out who has an account.
            raise HTTPException(status_code=401, detail="Wrong email or password.")
        audit.record(con, user.email, "login")
        if old := request.cookies.get(COOKIE):
            accounts.end_session(con, old)
        token = accounts.start_session(con, user)
        result = _describe(con, token, user)
    throttle.succeeded(address, body.email)
    response.set_cookie(
        COOKIE, token, max_age=accounts.SESSION_SECONDS, path="/",
        httponly=True,  # scripts can't read it
        samesite="strict",  # other sites can't send it
        # HTTPS only, except on this computer, where nothing travels over a network.
        secure=request.url.hostname not in ("localhost", "127.0.0.1", "::1"))
    return result


@router.post("/logout", status_code=204)
def logout(response: Response, session: Annotated[Session, Depends(require_session)]):
    """End this session, on the server too."""
    with closing(accounts.connect()) as con:
        audit.record(con, session.user.email, "logout")
        accounts.end_session(con, session.token)
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
