"""HTTP side of accounts: the /auth pages and the form/JSON endpoints behind them.

Every POST accepts a normal form post. When the request comes from the page's JavaScript
(`Accept: application/json`) it answers JSON {ok, next|error}; otherwise it redirects or
re-renders the page with the error, so the pages also work without JavaScript.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import guests
from app.auth.service import AuthError, AuthService, User

COOKIE = "pilot_session"
router = APIRouter(include_in_schema=False)


def get_auth(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth
    return service


def current_user(request: Request) -> User | None:
    return getattr(request.state, "user", None)


def _wants_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def _set_cookie(response: Response, request: Request, token: str, days: int | None = None) -> None:
    ttl = (days or request.app.state.settings.session_ttl_days) * 24 * 3600
    response.set_cookie(
        COOKIE, token, max_age=ttl, httponly=True, samesite="lax", path="/", secure=request.url.scheme == "https"
    )


def _page(request: Request, mode: str, **ctx: Any) -> HTMLResponse:
    from app.web import templates

    return templates.TemplateResponse(request, "auth.html", {"mode": mode, **ctx})


def _done(
    request: Request, next_url: str, token: str | None = None, message: str = "", days: int | None = None
) -> Response:
    response: Response
    if _wants_json(request):
        response = JSONResponse({"ok": True, "next": next_url, "message": message})
    else:
        response = RedirectResponse(next_url, status_code=status.HTTP_303_SEE_OTHER)
    if token:
        _set_cookie(response, request, token, days)
    return response


def _keep_guest_work(request: Request, user_id: str) -> None:
    """A guest who signs up or signs in keeps the reports and chats they made as a guest."""
    guest = current_user(request)
    if guest is not None and guest.guest and guest.id != user_id:
        guests.adopt(request.app, guest.id, user_id)


def _failed(request: Request, mode: str, error: str, **ctx: Any) -> Response:
    if _wants_json(request):
        return JSONResponse({"ok": False, "error": error}, status_code=status.HTTP_400_BAD_REQUEST)
    return _page(request, mode, error=error, **ctx)


def _guest_mode(request: Request) -> bool:
    return bool(request.app.state.settings.guest_mode)


@router.get("/auth", response_class=HTMLResponse)
def auth_page(request: Request, mode: str = "signin") -> Response:
    user = current_user(request)
    if user and not user.guest:  # a guest comes here to create a real account
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    mode = mode if mode in ("signin", "signup", "forgot", "sent") else "signin"
    return _page(request, mode, guest_mode=_guest_mode(request), is_guest=bool(user))


@router.post("/auth/guest")
def start_guest(request: Request, auth: AuthService = Depends(get_auth)) -> Response:
    """Continue as guest: a throwaway account, signed in at once, with a small budget (app/guests.py)."""
    if not _guest_mode(request):
        return _failed(request, "signin", "Guest access is switched off. Create an account instead.")
    if current_user(request):
        return _done(request, "/")
    guests.purge_expired(request.app)  # tidy up guests whose time ran out, while we are here
    days = request.app.state.settings.guest_ttl_days
    try:
        _, token = auth.start_guest(request.client.host if request.client else "unknown", days)
    except AuthError as exc:
        return _failed(request, "signin", str(exc))
    return _done(request, "/", token, message="Signed in as a guest", days=days)


@router.post("/auth/signup")
def signup(
    request: Request,
    email: str = Form(...),
    name: str = Form(""),
    password: str = Form(...),
    auth: AuthService = Depends(get_auth),
) -> Response:
    try:
        user = auth.signup(email, name, password)
    except AuthError as exc:
        return _failed(request, "signup", str(exc), email=email, name=name)
    return _done(request, f"/auth/verify?u={user.id}", message="Code sent")


@router.get("/auth/verify", response_class=HTMLResponse)
def verify_page(request: Request, u: str = "") -> Response:
    return _page(request, "verify", user_id=u)


@router.post("/auth/verify")
def verify(
    request: Request, u: str = Form(...), code: str = Form(...), auth: AuthService = Depends(get_auth)
) -> Response:
    try:
        token = auth.verify(u, code)
    except AuthError as exc:
        return _failed(request, "verify", str(exc), user_id=u)
    _keep_guest_work(request, u)
    return _done(request, "/", token)


@router.post("/auth/resend")
def resend(request: Request, u: str = Form(...), auth: AuthService = Depends(get_auth)) -> Response:
    try:
        auth.resend_code(u)
    except AuthError as exc:
        return _failed(request, "verify", str(exc), user_id=u)
    return _done(request, f"/auth/verify?u={u}", message="A new code is on its way")


@router.post("/auth/signin")
def signin(
    request: Request, email: str = Form(...), password: str = Form(...), auth: AuthService = Depends(get_auth)
) -> Response:
    try:
        user, token = auth.signin(email, password)
    except AuthError as exc:
        return _failed(request, "signin", str(exc), email=email)
    if token is None:
        return _done(request, f"/auth/verify?u={user.id}", message="Confirm your e-mail first")
    _keep_guest_work(request, user.id)
    return _done(request, "/", token)


@router.post("/auth/forgot")
def forgot(request: Request, email: str = Form(...), auth: AuthService = Depends(get_auth)) -> Response:
    try:
        auth.forgot(email, str(request.base_url))
    except AuthError as exc:
        return _failed(request, "forgot", str(exc), email=email)
    return _done(request, "/auth?mode=sent", message="If that address has an account, a reset link is on its way")


@router.get("/auth/reset", response_class=HTMLResponse)
def reset_page(request: Request, token: str = "", auth: AuthService = Depends(get_auth)) -> Response:
    if not auth.reset_valid(token):
        return _page(request, "forgot", error="This reset link is invalid or has expired. Request a new one.")
    return _page(request, "reset", token=token)


@router.post("/auth/reset")
def reset(
    request: Request, token: str = Form(...), password: str = Form(...), auth: AuthService = Depends(get_auth)
) -> Response:
    try:
        session_token = auth.reset(token, password)
    except AuthError as exc:
        return _failed(request, "reset", str(exc), token=token)
    return _done(request, "/", session_token)


@router.post("/auth/logout")
def logout(request: Request, auth: AuthService = Depends(get_auth)) -> Response:
    auth.end_session(request.cookies.get(COOKIE))
    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)  # signed out, "/" is the home page
    response.delete_cookie(COOKIE, path="/")
    return response
