"""Strict argument validation at the business service boundary."""

from .errors import FundingError

MAX_CENTS = 9_007_199_254_740_991
STATUSES = ("Pending", "Approved", "Rejected", "Paid")
REQUEST_FILTERS = ("status", "participant_id", "fund_id", "submitted_by_staff_id")


def validate_fields(arguments: dict, required=(), optional=()) -> None:
    if set(required) - arguments.keys() or arguments.keys() - set((*required, *optional)):
        raise FundingError("INVALID_INPUT", "Missing or unexpected arguments.")


def validate_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or value != value.strip():
        raise FundingError("INVALID_INPUT", f"{field} must be 1–128 characters without surrounding whitespace.")
    validate_text(value, field)
    return value


def validate_text(value: str, field: str) -> None:
    # SQLite's TEXT length checks stop at NUL. Reject it before binding the value.
    if "\x00" in value:
        raise FundingError("INVALID_INPUT", f"{field} cannot contain a null character.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise FundingError("INVALID_INPUT", f"{field} must be valid Unicode text.") from None


def record_id(arguments: dict, field: str) -> str:
    validate_fields(arguments, required=(field,))
    return validate_id(arguments[field], field)


def request_submission(arguments: dict) -> dict:
    validate_fields(
        arguments, required=("participant_id", "fund_id", "purpose", "amount_cents", "retry_key")
    )
    amount = arguments["amount_cents"]
    if type(amount) is not int or not 1 <= amount <= MAX_CENTS:
        raise FundingError("INVALID_INPUT", f"amount_cents must be an integer between 1 and {MAX_CENTS}.")

    purpose = arguments["purpose"]
    if not isinstance(purpose, str) or not 1 <= len(purpose.strip()) <= 500:
        raise FundingError("INVALID_INPUT", "purpose must contain 1–500 characters after trimming.")
    validate_text(purpose, "purpose")
    return {
        "participant_id": validate_id(arguments["participant_id"], "participant_id"),
        "fund_id": validate_id(arguments["fund_id"], "fund_id"),
        "purpose": purpose.strip(),
        "amount_cents": amount,
        "retry_key": validate_id(arguments["retry_key"], "retry_key"),
    }


def request_filters(arguments: dict) -> dict:
    validate_fields(arguments, optional=REQUEST_FILTERS)
    filters = {}
    for field, value in arguments.items():
        if field == "status":
            if not isinstance(value, str) or value not in STATUSES:
                raise FundingError("INVALID_INPUT", "status must be Pending, Approved, Rejected, or Paid.")
            filters[field] = value
        else:
            filters[field] = validate_id(value, field)
    return filters
