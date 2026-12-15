from uuid import UUID

from pydantic import ValidationError


class TripNotFoundError(Exception):
    def __init__(self, trip_id: UUID) -> None:
        super().__init__(f"Trip {trip_id} was not found")


class DatabaseUnavailableError(Exception):
    """The application cannot open a database session."""


class TripStateConflictError(Exception):
    """The operation is unavailable for the current trip state."""

    def __init__(self, message: str, *, code: str = "trip_state_conflict") -> None:
        super().__init__(message)
        self.code = code


class StoredTripDataError(Exception):
    """Stored trip requirements could not be interpreted safely."""


class TripRequirementsValidationError(Exception):
    """A merged or confirmed requirements snapshot failed validation."""

    def __init__(self, error: ValidationError) -> None:
        super().__init__("Trip requirements are invalid.")
        self.details = [
            {**detail, "loc": ("requirements", *detail["loc"])}
            for detail in error.errors(include_url=False, include_context=False, include_input=False)
        ]
