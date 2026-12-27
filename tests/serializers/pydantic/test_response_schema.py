import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Annotated, Any, NewType, TypeVar

import pytest
from pydantic import BaseModel, Field
from typing_extensions import TypeAliasType, TypedDict

from fast_depends import Provider
from fast_depends.core import build_call_model
from fast_depends.pydantic import PydanticSerializer
from fast_depends.pydantic._compat import PYDANTIC_V2
from tests.marks import pydanticV1, pydanticV2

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
    expected = ["userId" if PYDANTIC_V2 else "user_id"]
    assert schema[key]["User"]["required"] == list(encoded) == expected
    assert list(schema[key]["User"]["properties"]) == expected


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
    for item, value, key in [
        (plain, encoded[0], "user_id"),
        (nested, encoded[1]["record"], "userId"),
    ]:
        fields = resolve(item)["properties"]
        assert list(fields) == list(value) == [key, "child"]
        assert resolve(item)["required"] == [key, "child"]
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


class First(TypedDict):
    user_id: Annotated[int, Field(alias="userId")]
    child: "Second | None"


class Second(TypedDict):
    user_id: Annotated[int, Field(alias="userId")]
    child: First | None


@pydanticV2
def test_mutually_recursive_definitions() -> None:
    class Envelope(BaseModel):
        first: First
        second: Second

    serializer = PydanticSerializer()(
        name="test", options=[], response_type=tuple[First, Second, Envelope]
    )
    schema = serializer.get_response_schema()
    assert schema is not None
    definitions = schema["$defs"]

    def check_cycle(first: dict[str, str], second: dict[str, str], key: str) -> None:
        for parent, child in ((first, second), (second, first)):
            item = definitions[parent["$ref"].split("/")[-1]]
            assert list(item["properties"]) == item["required"] == [key, "child"]
            assert item["properties"]["child"]["anyOf"][0] == child

    first, second, envelope = schema["prefixItems"]
    check_cycle(first, second, "user_id")
    nested = definitions[envelope["$ref"].split("/")[-1]]["properties"]
    check_cycle(nested["first"], nested["second"], "userId")


@pydanticV1
def test_inspecting_dataclasses_never_changes_their_constructor() -> None:
    @dataclass(init=False)
    class Result:
        value: int

        def __init__(self, *, raw: str):
            self.value = int(raw)

    @dataclass
    class Plain:
        value: int

    class Envelope(TypedDict):
        first: int
        second: int
        result: Result

    def handler() -> Result:
        return Result(raw="42")

    original = Result.__init__
    assert handler().value == 42
    for annotation in (
        Result,
        Plain,
        list[Result],
        Envelope,
        Annotated[Result, 42],
        TypeVar("T", bound=Result),
        NewType("Alias", Result),
    ):
        handler.__annotations__["return"] = annotation
        call = build_call_model(
            handler,
            dependency_provider=Provider(),
            serializer_cls=PydanticSerializer(),
            serialize_result=False,
        )
        assert call.serializer is not None
        with pytest.raises(TypeError, match="stdlib dataclass"):
            call.serializer.get_response_schema()
        assert Result.__init__ is original
        assert handler().value == 42
        with pytest.raises(TypeError, match="unexpected keyword"):
            Plain(1, extra=True)  # type: ignore[call-arg]


@pydanticV2
def test_generic_encoding_ignores_validator_json_config() -> None:
    factory = PydanticSerializer(
        pydantic_config={
            "ser_json_bytes": "base64",
            "ser_json_temporal": "seconds",
            "ser_json_timedelta": "float",
        }
    )
    now = datetime(2021, 1, 1, tzinfo=timezone.utc)
    for tp, value, fmt in (
        (timedelta, timedelta(seconds=90), "duration"),
        (datetime, now, "date-time"),
        (bytes, b"ab", "binary"),
    ):
        serializer = factory(name="test", options=[], response_type=tp)
        assert serializer.get_response_schema() == {"type": "string", "format": fmt}
        assert isinstance(json.loads(factory.encode([value]))[0], str)
    nested = factory(name="test", options=[], response_type=list[bytes])
    assert nested.get_response_schema() == {
        "type": "array",
        "items": {"type": "string", "format": "binary"},
    }
    assert factory.encode([b"ab"]) == b'["ab"]'
    assert factory.encode(b"ab") == b"ab"


Payload = TypeAliasType("Payload", bytes)


@pydanticV2
def test_shared_bytes_alias_respects_model_encoding() -> None:
    class Packet(BaseModel):
        model_config = {"ser_json_bytes": "base64"}
        data: Payload

    factory = PydanticSerializer()
    serializer = factory(name="test", options=[], response_type=tuple[Payload, Packet])
    schema = serializer.get_response_schema()
    assert schema is not None
    definitions = schema["$defs"]
    raw, packet = schema["prefixItems"]
    nested = definitions[packet["$ref"].split("/")[-1]]["properties"]["data"]
    assert raw != nested
    assert definitions[raw["$ref"].split("/")[-1]]["format"] == "binary"
    # Older Pydantic versions don't describe model-level base64 themselves.
    assert (
        definitions[nested["$ref"].split("/")[-1]]
        == Packet.model_json_schema(mode="serialization")["$defs"]["Payload"]
    )
    assert json.loads(factory.encode((b"ab", Packet(data=b"ab")))) == [
        "ab",
        {"data": "YWI="},
    ]


@pydanticV2
def test_only_model_owned_serializers_exclude_fields() -> None:
    class Mapping(TypedDict):
        value: Annotated[int, Field(exclude=True)]

    @dataclass
    class Plain:
        value: Annotated[int, Field(exclude=True)]

    class Model(BaseModel):
        value: int = Field(exclude=True)

    factory = PydanticSerializer()
    for tp in (Mapping, Plain, Model):
        serializer = factory(name="test", options=[], response_type=tp)
        schema = serializer.get_response_schema()
        assert schema is not None
        expected = {} if tp is Model else {"value": 1}
        assert json.loads(factory.encode(serializer.response({"value": 1}))) == expected
        assert list(schema["properties"]) == schema.get("required", []) == list(expected)


def test_serializer_import() -> None:
    from fast_depends.library.serializer import Serializer
    from fast_depends.pydantic.serializer import Serializer as Imported

    assert Imported is Serializer
