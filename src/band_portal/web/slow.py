"""A limit on how long requests may take to arrive."""

import asyncio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

BODY_TIME = 30  # seconds for a whole form
UPLOAD_PAUSE = 120  # seconds without any new data, as in upload.js


class SlowBodies:
    """Give up on visitors who stop sending.

    Otherwise anyone could keep requests half sent, until the server can't accept
    any more connections.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        now = asyncio.get_running_loop().time
        uploading = scope["path"].startswith("/uploads/")
        deadline = now() + BODY_TIME
        waiting = True  # for more of the body, not for the visitor to leave

        async def limited() -> Message:
            nonlocal waiting
            if not waiting:
                return await receive()
            try:
                until = now() + UPLOAD_PAUSE if uploading else deadline
                async with asyncio.timeout_at(until):
                    message = await receive()
            except TimeoutError:
                return {"type": "http.disconnect"}
            waiting = message.get("more_body", False)
            return message

        await self.app(scope, limited, send)
