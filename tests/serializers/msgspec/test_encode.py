from typing import Any, NewType

import pytest
from msgspec import Struct

from fast_depends.msgspec.serializer import MsgSpecSerializer
from tests.serializers.params import comptex_params, parametrized

Payload = NewType("Payload", bytes)


class SimpleStruct(Struct):
    r: str


@pytest.mark.parametrize(
    ("message", "expected_message"),
    (
        *parametrized,
        *comptex_params,
        pytest.param(Payload(b"\xff"), b"\xff", id="newtype"),
        pytest.param([Payload(b"\xff")], b'["/w=="]', id="nested-newtype"),
        pytest.param(bytearray(b"\xff"), b'"/w=="', id="bytearray"),
        pytest.param(
            SimpleStruct(r="hello!"),
            b'{"r":"hello!"}',
            id="struct",
        ),
    ),
)
def test_encode(
    message: Any,
    expected_message: bytes,
) -> None:
    msg = MsgSpecSerializer.encode(message)
    assert msg == expected_message
