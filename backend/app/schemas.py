"""Request text must survive both UTF-8 encoding and PostgreSQL storage."""

from fastapi import HTTPException
from pydantic import BaseModel, model_validator


def validate_text(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        # Do not echo the invalid value: a JSON validation response cannot encode
        # lone surrogates either.
        raise HTTPException(422, "文本必须是有效的 UTF-8，不能包含空字符") from exc
    if "\x00" in value:
        raise HTTPException(422, "文本必须是有效的 UTF-8，不能包含空字符")
    return value


class RequestBody(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def valid_text(cls, value):
        # Validate nested workspace operations, templates and test cases before
        # Pydantic can include malformed text in its own error response.
        pending = [value]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                validate_text(item)
            elif isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, (list, tuple)):
                pending.extend(item)
        return value
