from typing import Annotated, NewType

import msgspec
import pytest

from fast_depends import Provider
from fast_depends.core import build_call_model
from fast_depends.msgspec import MsgSpecSerializer


class Node(msgspec.Struct, rename="camel"):
    user_id: int
    children: "list[Node]" = msgspec.field(default_factory=list)


@pytest.mark.parametrize("wrapped", [True, False])
def test_recursive_result(wrapped: bool) -> None:
    def handler() -> Node:
        raise AssertionError

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=MsgSpecSerializer(use_fastdepends_errors=wrapped),
        serialize_result=False,
    )
    assert call.serializer is not None
    schema = call.serializer.get_response_schema()
    assert schema is not None
    assert schema["$ref"] == "#/$defs/Node"
    node = schema["$defs"]["Node"]
    assert node["required"] == ["userId"]
    assert node["properties"]["children"]["items"] == {"$ref": schema["$ref"]}


Payload = NewType("Payload", bytes)


def test_only_top_level_bytes_bypass_json() -> None:
    factory = MsgSpecSerializer()
    raw = {"type": "string", "format": "binary"}
    encoded = {"type": "string", "contentEncoding": "base64"}
    for tp, expected in (
        (bytes, raw),
        (Payload, raw),
        (Payload | None, {"anyOf": [raw, {"type": "null"}]}),
        (Annotated[Payload, msgspec.Meta(min_length=2)], {**raw, "minLength": 2}),
        (list[Payload], {"type": "array", "items": encoded}),
        (bytearray, encoded),
        (bytes | list[bytes], {"anyOf": [raw, {"type": "array", "items": encoded}]}),
        (Annotated[bytes | None, 42], {"anyOf": [raw, {"type": "null"}]}),
        (Annotated[bytes, 42], raw),
        (
            Annotated[bytes, msgspec.Meta(min_length=2, max_length=10)],
            {**raw, "minLength": 2, "maxLength": 10},
        ),
        (
            Annotated[bytes, msgspec.Meta(description="raw")],
            {**raw, "description": "raw"},
        ),
    ):
        serializer = factory(name="test", options=[], response_type=tp)
        assert serializer.get_response_schema() == expected
    assert factory.encode(Payload(b"\xff")) == b"\xff"
    assert factory.encode([Payload(b"\xff")]) == b'["/w=="]'
    assert factory.encode(bytearray(b"\xff")) == b'"/w=="'


def test_serializer_import() -> None:
    from fast_depends.library.serializer import Serializer
    from fast_depends.msgspec.serializer import Serializer as Imported

    assert Imported is Serializer
