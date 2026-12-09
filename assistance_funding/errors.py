"""Business errors shared by the service and the future MCP adapter."""


class FundingError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code

    def as_failure(self) -> dict:
        return {"error": {"code": self.code, "message": str(self)}}


def not_found() -> FundingError:
    return FundingError("NOT_FOUND", "Record not found.")
