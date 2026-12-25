"""``APIRoute`` subclass that marks every response ``Cache-Control: no-store``.

Shared by the auth and MFA routers (AUTH-COOKIES §7.3): their responses carry session
state, user details or, for ``/api/mfa/enroll``, the TOTP secret, so no proxy or browser
cache may keep them.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

NO_STORE = "no-store"


class NoStoreRoute(APIRoute):
    """Route class that sends ``Cache-Control: no-store`` on every response.

    Covers both returned responses and ``HTTPException`` errors (including those raised
    by dependencies, such as a 401 from the auth dependency).
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the default handler to stamp ``Cache-Control: no-store``."""
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                response = await original(request)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": NO_STORE}
                raise
            response.headers["Cache-Control"] = NO_STORE
            return response

        return handler
