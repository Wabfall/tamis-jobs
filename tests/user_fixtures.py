"""Test accounts and applications on behalf of a user.

Shared toolbox (amendment of 2026-09-22, point 12): batch 1 ships it, every
following batch imports it instead of making a competing one.
"""
from aiohttp import web

from src.users import OWNER_USER_ID, UserRepository

PASSWORD = "un mot de passe assez long"


def make_user(db, email="b@exemple.fr", name="B", *, admin=False):
    """Creates an account with a usable password (in the sense of
    `UserRepository.verify`), but is not used to log in in these tests.

    Two calls without an explicit email on the same database compete for the
    same default address and the second raises `ValueError` (address already
    taken): a clear `ValueError`, not a trap, but name the email on every call
    beyond the first on a shared database.
    """
    return UserRepository(db).create(email, name, PASSWORD, is_admin=admin)


def app_as(db, user_id: int = OWNER_USER_ID, *,
           impersonator_id: int | None = None) -> web.Application:
    """An application where every request is `user_id`'s.

    Neither cookie nor `Origin`: the tests using it check routes, not
    authentication. Account #1 exists in every database (migration 1), so the
    default value works everywhere.

    `impersonator_id` simulates an impersonation: `request['user']` stays the
    victim (`user_id`), `request['impersonator']` carries the admin holding the
    mouse. Useful to check, at a route's level, that no handler lets itself be
    fooled by the impersonator rather than by the displayed identity (see
    `src/auth/guards.py:require_admin`).

    Both ids are resolved here, before returning the application, and not on
    every request: an invented `user_id` or `impersonator_id` (typo, id from
    another database) must not degrade into a silent `None`. `current_user`
    would then return a well-formed 401, and an impersonation test forged on a
    wrong id would simply see the impersonation disappear: two ways of making a
    test pass for the wrong reason, without warning. A fixture that lies like
    this costs more than a loud failure right away.
    """
    users = UserRepository(db)
    user = users.get(user_id)
    if user is None:
        raise LookupError(
            f"app_as: aucun compte avec l'id {user_id!r} (user_id)")
    impersonator = None
    if impersonator_id is not None:
        impersonator = users.get(impersonator_id)
        if impersonator is None:
            raise LookupError(
                "app_as: aucun compte avec l'id "
                f"{impersonator_id!r} (impersonator_id)")

    @web.middleware
    async def as_user(request, handler):
        request["user"] = user
        request["impersonator"] = impersonator
        return await handler(request)

    return web.Application(middlewares=[as_user])
