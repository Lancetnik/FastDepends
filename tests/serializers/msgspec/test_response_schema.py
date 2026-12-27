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
