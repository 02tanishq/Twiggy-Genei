"""Structured tool errors.

Raising `TwiggyError` from a tool makes the MCP result `isError: true`, and its text content is
this JSON, so any agent can read the code and recover:

    {"ok": false, "error": "ALLERGEN_CONFLICT", "message": "...", "details": {...},
     "suggestions": [...]}
"""

import json
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

ERROR_CODES = (
    "UNAUTHORIZED",
    "NOT_FOUND",
    "ALLERGEN_CONFLICT",
    "DIET_CONFLICT",
    "AVOID_CONFLICT",
    "RESTAURANT_CLOSED",
    "CART_RESTAURANT_CONFLICT",
    "CART_EMPTY",
    "QUANTITY_LIMIT",
    "CONFIRMATION_INVALID",
    "CONFIRMATION_EXPIRED",
    "CONFIRMATION_USED",
    "CART_CHANGED",
    "ACK_REQUIRED",
    "NOT_CANCELLABLE",
)


class TwiggyError(ToolError):
    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        suggestions: list[dict[str, Any]] | None = None,
    ) -> None:
        assert code in ERROR_CODES, code
        self.code = code
        self.payload = {
            "ok": False,
            "error": code,
            "message": message,
            "details": details or {},
            "suggestions": suggestions or [],
        }
        super().__init__(json.dumps(self.payload, ensure_ascii=False))
