import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from fast_depends import Provider
from fast_depends.core import build_call_model
from fast_depends.pydantic import PydanticSerializer
from fast_depends.pydantic._compat import PYDANTIC_V2
from tests.marks import pydanticV2

if TYPE_CHECKING or PYDANTIC_V2:
    from pydantic import PlainSerializer, computed_field


class User(BaseModel):
    user_id: int = Field(alias="userId")


@pytest.mark.parametrize("wrapped", [True, False])
def test_nested_model_alias(wrapped: bool) -> None:
    def handler() -> list[User]:
        raise AssertionError

    factory = PydanticSerializer(use_fastdepends_errors=wrapped)
    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None
    schema = call.serializer.get_response_schema()
    assert schema is not None
    key = "$defs" if PYDANTIC_V2 else "definitions"
    assert schema["items"] == {"$ref": f"#/{key}/User"}
    encoded = json.loads(factory.encode(User(userId=1)))
    assert schema[key]["User"]["required"] == list(encoded)


class Record(TypedDict):
    user_id: Annotated[int, Field(alias="userId")]
    child: "Record | None"


@pydanticV2
def test_shared_recursive_aliases_inside_and_outside_model() -> None:
    class Envelope(BaseModel):
        record: Record

    factory = PydanticSerializer()
    serializer = factory(name="test", options=[], response_type=tuple[Record, Envelope])
    record = {"userId": 1, "child": None}
    encoded = json.loads(
        factory.encode(serializer.response((record, {"record": record})))
    )
    schema = serializer.get_response_schema()
    assert schema is not None

    definitions: dict[str, dict[str, Any]] = schema["$defs"]

    def resolve(item: dict[str, Any]) -> dict[str, Any]:
        return definitions[item["$ref"].split("/")[-1]]

    plain, envelope = schema["prefixItems"]
    nested = resolve(envelope)["properties"]["record"]
    for item, value in [(plain, encoded[0]), (nested, encoded[1]["record"])]:
        fields = resolve(item)["properties"]
        assert list(fields) == list(value)
        assert fields["child"]["anyOf"][0] == item


@pydanticV2
def test_generic_encoding_ignores_annotation_only_serializer() -> None:
    @dataclass
    class Result:
        value: Annotated[int, PlainSerializer(lambda x: str(x), return_type=str)]

    serializer = PydanticSerializer()(name="test", options=[], response_type=Result)
    schema = serializer.get_response_schema()
    assert schema is not None
    assert schema["properties"]["value"]["type"] == "integer"
    assert PydanticSerializer.encode(Result(1)) == b'{"value":1}'


@pydanticV2
def test_model_retains_its_own_serializers() -> None:
    class Result(BaseModel):
        value: Annotated[int, PlainSerializer(lambda x: str(x), return_type=str)]

        @computed_field  # type: ignore[prop-decorator]
        @property
        def twice(self) -> int:
            return self.value * 2

    serializer = PydanticSerializer()(name="test", options=[], response_type=Result)
    schema = serializer.get_response_schema()
    assert schema is not None
    assert schema["properties"]["value"]["type"] == "string"
    assert schema["properties"]["twice"]["type"] == "integer"
    assert json.loads(PydanticSerializer.encode(Result(value=1))) == {
        "value": "1",
        "twice": 2,
    }
