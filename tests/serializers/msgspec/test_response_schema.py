from typing import Annotated, Any, NewType

import msgspec
import pytest
from dirty_equals import IsPartialDict

from fast_depends import Provider, inject
from fast_depends.core import build_call_model
from fast_depends.msgspec import MsgSpecSerializer


class Node(msgspec.Struct, rename="camel"):
    user_id: int
    children: "list[Node]" = msgspec.field(default_factory=list)


@pytest.mark.parametrize("wrapped", (True, False), ids=("wrapped", "native"))
def test_recursive_result(provider: Provider, wrapped: bool) -> None:
    def handler() -> Node:
        raise AssertionError("unreachable")

    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=MsgSpecSerializer(use_fastdepends_errors=wrapped),
        serialize_result=False,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == IsPartialDict(
        {
            "$ref": "#/$defs/Node",
            "$defs": {
                "Node": IsPartialDict(
                    required=["userId"],
                    properties={
                        "userId": {"type": "integer"},
                        "children": IsPartialDict(
                            type="array", items={"$ref": "#/$defs/Node"}
                        ),
                    },
                )
            },
        }
    )


def test_unsupported_response_type(provider: Provider) -> None:
    class Unsupported:
        pass

    def handler() -> Unsupported:
        return Unsupported()

    factory = MsgSpecSerializer()
    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None

    with pytest.raises(TypeError):
        call.serializer.get_response_schema()
    run = inject(serializer_cls=factory)(handler, model=call)
    assert isinstance(run(), Unsupported)


Payload = NewType("Payload", bytes)
BINARY = {"type": "string", "format": "binary"}
BASE64 = {"type": "string", "contentEncoding": "base64"}


@pytest.mark.parametrize(
    ("response_type", "expected"),
    (
        pytest.param(bytes, BINARY, id="bytes"),
        pytest.param(Payload, BINARY, id="newtype"),
        pytest.param(
            Payload | None, {"anyOf": [BINARY, {"type": "null"}]}, id="optional-newtype"
        ),
        pytest.param(
            Annotated[Payload, msgspec.Meta(min_length=2)],
            {**BINARY, "minLength": 2},
            id="constrained-newtype",
        ),
        pytest.param(
            list[Payload], {"type": "array", "items": BASE64}, id="nested-newtype"
        ),
        pytest.param(bytearray, BASE64, id="bytearray"),
        pytest.param(
            bytes | list[bytes],
            {"anyOf": [BINARY, {"type": "array", "items": BASE64}]},
            id="raw-or-nested",
        ),
        pytest.param(
            Annotated[bytes | None, 42],
            {"anyOf": [BINARY, {"type": "null"}]},
            id="annotated-union",
        ),
        pytest.param(Annotated[bytes, 42], BINARY, id="annotated-bytes"),
        pytest.param(
            Annotated[bytes, msgspec.Meta(min_length=2, max_length=10)],
            {**BINARY, "minLength": 2, "maxLength": 10},
            id="length-constraints",
        ),
        pytest.param(
            Annotated[bytes, msgspec.Meta(description="raw")],
            {**BINARY, "description": "raw"},
            id="description",
        ),
    ),
)
def test_bytes_response(response_type: Any, expected: dict[str, Any]) -> None:
    serializer = MsgSpecSerializer()(
        name="handler", options=[], response_type=response_type
    )

    schema = serializer.get_response_schema()

    assert schema == expected
