"""Keep raw JSON monetary limits precise until their scale and range are checked."""
import json
from collections.abc import Callable
from decimal import Decimal, DecimalException

from fastapi import HTTPException, Request


def exact_json_amount(field: str, validate: Callable, *, nullable: bool = False):
    """FastAPI's normal JSON decoder has already converted literals to floats.

    Check the cached bytes before body model validation. This also rejects
    duplicate amounts, so a later null can never erase a numeric cap.
    """
    def unique_amount(pairs):
        data = {}
        for key, value in pairs:
            if key == field and key in data:
                raise ValueError(f"{field} 不能重复指定")
            data[key] = value
        return data

    async def check(request: Request) -> None:
        try:
            data = json.loads(await request.body(), parse_float=Decimal, parse_int=Decimal,
                              parse_constant=Decimal, object_pairs_hook=unique_amount)
            if not isinstance(data, dict) or field not in data:
                return  # The model handles missing fields and non-object bodies.
            value = data[field]
            if nullable and value is None:
                return
            if not isinstance(value, Decimal):
                raise ValueError(f"{field} 必须为数字")
            validate(value)
        except (DecimalException, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return check
