from uuid import UUID


class TripNotFoundError(Exception):
    def __init__(self, trip_id: UUID) -> None:
        super().__init__(f"Trip {trip_id} was not found")


class DatabaseUnavailableError(Exception):
    """The application cannot open a database session."""
