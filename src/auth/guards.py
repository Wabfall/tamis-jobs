"""What handlers ask of the request: who is speaking, and in what capacity."""
from aiohttp import web

from src.i18n.web import tr
from src.users import User


def current_user(request) -> User:
    """The request's user. The middleware set it on every non-public route;
    its absence here is a wiring defect, not a use case, and turns into a
    401 rather than a KeyError as a 500."""
    user = request.get("user")
    if user is None:
        raise web.HTTPUnauthorized(text=tr("authentication required"))
    return user


def require_admin(request) -> User:
    """Like `current_user`, but requires administration.

    Under impersonation, `request['user']` is the displayed identity (the
    victim), never the impersonator: this function only reads
    `request['user']`, so an admin imitating a non-admin member is refused
    here, exactly like the member themselves. Getting one's powers back by
    passing for someone else would be the opposite flaw.
    """
    user = current_user(request)
    if not user.is_admin:
        raise web.HTTPForbidden(text=tr("reserved for administrators"))
    return user
