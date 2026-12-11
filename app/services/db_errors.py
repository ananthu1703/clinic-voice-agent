from sqlalchemy.exc import IntegrityError


def violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the constraint or unique index an INSERT/UPDATE broke, if Postgres said.

    SQLAlchemy wraps the asyncpg error; the original carries `constraint_name`.
    """
    original = getattr(exc.orig, "__cause__", None) or exc.orig
    return getattr(original, "constraint_name", None)
