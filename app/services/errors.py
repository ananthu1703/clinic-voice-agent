class ServiceError(Exception):
    """A business rule said no. The message is safe to show (or say) to the caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(ServiceError):
    pass


class ConflictError(ServiceError):
    pass


class SlotUnavailableError(ConflictError):
    """The slot is taken, in the past, or doesn't exist for this clinic."""


class AmbiguousPatientError(ServiceError):
    """More than one patient matches; the receptionist must ask for more detail."""
