"""The error every part of the portal uses to refuse a request."""


class PortalError(Exception):
    """A request was refused, with a message that is safe to show."""

    def __init__(self, message: str, status: int = 400) -> None:
        """Keep the message and the HTTP status that fits it."""
        super().__init__(message)
        self.message = message
        self.status = status


class AlreadyCreated(PortalError):
    """A consumed submission can only be retried or explicitly started anew."""

    def __init__(
        self, message: str, original_id: int | None, status: int = 409
    ) -> None:
        super().__init__(message, status)
        self.original_id = original_id
