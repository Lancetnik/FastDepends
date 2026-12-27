import json
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from inspect import Parameter
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from dirty_equals import IsPartialDict
from pydantic import BaseModel, Field
from typing_extensions import TypeAliasType, TypedDict

from fast_depends import Provider, ValidationError, inject
from fast_depends.core import build_call_model
from fast_depends.pydantic import PydanticSerializer
from fast_depends.pydantic._compat import PYDANTIC_V2
from tests.marks import pydanticV1, pydanticV2

if TYPE_CHECKING or PYDANTIC_V2:
    from pydantic import PlainSerializer, computed_field


class User(BaseModel):
    user_id: int = Field(alias="userId")


class Record(TypedDict):
    user_id: Annotated[int, Field(alias="userId")]
    child: "Record | None"


class First(TypedDict):
    user_id: Annotated[int, Field(alias="userId")]
    child: "Second | None"


class Second(TypedDict):
    group_id: Annotated[int, Field(alias="groupId")]
    child: First | None


Payload = TypeAliasType("Payload", bytes)


def resolve(schema: dict[str, Any], ref: dict[str, str]) -> dict[str, Any]:
    """Follow a local reference without assuming Pydantic's definition names."""
    _, definitions, name = ref["$ref"].split("/")
    result: dict[str, Any] = schema[definitions][name]
    return result


@pydanticV2
@pytest.mark.parametrize("wrapped", (True, False), ids=("wrapped", "native"))
def test_nested_model_alias(provider: Provider, wrapped: bool) -> None:
    def handler() -> list[User]:
        raise AssertionError("unreachable")

    factory = PydanticSerializer(use_fastdepends_errors=wrapped)
    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == IsPartialDict(
        {
            "type": "array",
            "items": {"$ref": "#/$defs/User"},
            "$defs": {
                "User": IsPartialDict(
                    required=["userId"],
                    properties={"userId": IsPartialDict(type="integer")},
                )
            },
        }
    )
    assert json.loads(factory.encode(User(userId=1))) == {"userId": 1}


@pydanticV2
def test_shared_recursive_aliases_inside_and_outside_model() -> None:
    class Envelope(BaseModel):
        record: Record

    factory = PydanticSerializer()
    serializer = factory(
        name="handler", options=[], response_type=tuple[Record, Envelope]
    )
    record = {"userId": 1, "child": None}

    schema = serializer.get_response_schema()
    value = serializer.response((record, {"record": record}))

    assert schema is not None
    plain, envelope = schema["prefixItems"]
    nested = resolve(schema, envelope)["properties"]["record"]
    assert resolve(schema, plain) == recursive_record("user_id", plain)
    assert resolve(schema, nested) == recursive_record("userId", nested)
    assert json.loads(factory.encode(value)) == [
        {"user_id": 1, "child": None},
        {"record": {"userId": 1, "child": None}},
    ]


@pydanticV2
def test_mutually_recursive_definitions() -> None:
    class Envelope(BaseModel):
        first: First
        second: Second

    serializer = PydanticSerializer()(
        name="handler", options=[], response_type=tuple[First, Second, Envelope]
    )

    schema = serializer.get_response_schema()

    assert schema is not None
    first, second, envelope = schema["prefixItems"]
    nested = resolve(schema, envelope)["properties"]
    assert resolve(schema, first) == recursive_record("user_id", second)
    assert resolve(schema, second) == recursive_record("group_id", first)
    assert resolve(schema, nested["first"]) == recursive_record(
        "userId", nested["second"]
    )
    assert resolve(schema, nested["second"]) == recursive_record(
        "groupId", nested["first"]
    )


def recursive_record(key: str, child: dict[str, str]) -> IsPartialDict:
    return IsPartialDict(
        required=[key, "child"],
        properties={
            key: IsPartialDict(type="integer"),
            "child": IsPartialDict(anyOf=[child, {"type": "null"}]),
        },
    )


@pydanticV2
def test_generic_encoding_ignores_root_serializer() -> None:
    annotation = Annotated[int, PlainSerializer(lambda x: str(x), return_type=str)]
    serializer = PydanticSerializer()(
        name="handler", options=[], response_type=annotation
    )

    assert serializer.get_response_schema() == {"type": "integer"}
    assert PydanticSerializer.encode(serializer.response(1)) == b"1"


@pydanticV2
def test_generic_encoding_ignores_field_serializer() -> None:
    @dataclass
    class Result:
        value: Annotated[int, PlainSerializer(lambda x: str(x), return_type=str)]

    serializer = PydanticSerializer()(name="handler", options=[], response_type=Result)

    schema = serializer.get_response_schema()

    assert schema == IsPartialDict(properties={"value": IsPartialDict(type="integer")})
    assert PydanticSerializer.encode(Result(1)) == b'{"value":1}'


@pydanticV2
def test_model_retains_its_own_serializers() -> None:
    class Result(BaseModel):
        value: Annotated[int, PlainSerializer(lambda x: str(x), return_type=str)]

        @computed_field  # type: ignore[prop-decorator]
        @property
        def twice(self) -> int:
            return self.value * 2

    serializer = PydanticSerializer()(name="handler", options=[], response_type=Result)

    schema = serializer.get_response_schema()

    assert schema == IsPartialDict(
        properties={
            "value": IsPartialDict(type="string"),
            "twice": IsPartialDict(type="integer"),
        }
    )
    assert json.loads(PydanticSerializer.encode(Result(value=1))) == {
        "value": "1",
        "twice": 2,
    }


@pydanticV2
def test_unchecked_result_adapter_is_lazy(provider: Provider) -> None:
    calls = 0

    class Result(int):
        @classmethod
        def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> Any:
            nonlocal calls
            calls += 1
            return handler(int)

    def handler() -> Result:
        return Result(42)

    factory = PydanticSerializer()
    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None
    assert calls == 0

    run = inject(serializer_cls=factory)(handler, model=call)
    assert run() == 42
    assert calls == 0

    schema = call.serializer.get_response_schema()

    assert schema == {"type": "integer"}
    assert calls == 1


@pydanticV2
@pytest.mark.parametrize(
    ("serialize_result", "expectation"),
    (
        pytest.param(True, pytest.raises(ValidationError), id="strict"),
        pytest.param(False, nullcontext(), id="unchecked"),
    ),
)
def test_inspection_preserves_strict_validation(
    provider: Provider, serialize_result: bool, expectation: AbstractContextManager[Any]
) -> None:
    def handler() -> int:
        return "1"  # type: ignore[return-value]

    factory = PydanticSerializer(pydantic_config={"strict": True})
    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=factory,
        serialize_result=serialize_result,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == {"type": "integer"}
    run = inject(serializer_cls=factory)(handler, model=call)
    with expectation:
        assert run() == "1"


@pydanticV2
class TestGenericEncoding:
    factory = PydanticSerializer(
        pydantic_config={
            "ser_json_bytes": "base64",
            "ser_json_temporal": "seconds",
            "ser_json_timedelta": "float",
        }
    )

    @pytest.mark.parametrize(
        ("value", "expected_format", "encoded"),
        (
            pytest.param(timedelta(seconds=30), "duration", "PT30S", id="timedelta"),
            pytest.param(
                datetime(2021, 1, 1, tzinfo=timezone.utc),
                "date-time",
                "2021-01-01T00:00:00Z",
                id="datetime",
            ),
        ),
    )
    def test_ignores_validator_json_config(
        self, value: datetime | timedelta, expected_format: str, encoded: str
    ) -> None:
        serializer = self.factory(name="handler", options=[], response_type=type(value))

        schema = serializer.get_response_schema()

        assert schema == {"type": "string", "format": expected_format}
        assert json.loads(self.factory.encode(value)) == encoded
        assert json.loads(self.factory.encode([value])) == [encoded]

    def test_raw_bytes(self) -> None:
        serializer = self.factory(name="handler", options=[], response_type=bytes)

        assert serializer.get_response_schema() == {"type": "string", "format": "binary"}
        assert self.factory.encode(b"ab") == b"ab"

    def test_nested_bytes(self) -> None:
        serializer = self.factory(name="handler", options=[], response_type=list[bytes])

        schema = serializer.get_response_schema()

        assert schema == {
            "type": "array",
            "items": {"type": "string", "format": "binary"},
        }
        assert self.factory.encode([b"ab"]) == b'["ab"]'


@pydanticV2
def test_shared_bytes_alias_respects_model_encoding() -> None:
    class Packet(BaseModel):
        model_config = {"ser_json_bytes": "base64"}
        data: Payload

    factory = PydanticSerializer()
    serializer = factory(name="handler", options=[], response_type=tuple[Payload, Packet])

    schema = serializer.get_response_schema()

    assert schema is not None
    raw, packet = schema["prefixItems"]
    nested = resolve(schema, packet)["properties"]["data"]
    assert raw != nested
    assert resolve(schema, raw) == IsPartialDict(format="binary")
    # Older Pydantic versions don't describe model-level base64 themselves.
    assert (
        resolve(schema, nested)
        == Packet.model_json_schema(mode="serialization")["$defs"]["Payload"]
    )
    assert json.loads(factory.encode((b"ab", Packet(data=b"ab")))) == [
        "ab",
        {"data": "YWI="},
    ]


class Mapping(TypedDict):
    value: Annotated[int, Field(exclude=True)]


@dataclass
class Plain:
    value: Annotated[int, Field(exclude=True)]


class Model(BaseModel):
    value: int = Field(exclude=True)


@pydanticV2
@pytest.mark.parametrize(
    ("response_type", "expected"),
    (
        pytest.param(Mapping, {"value": 1}, id="typed-dict"),
        pytest.param(Plain, {"value": 1}, id="dataclass"),
        pytest.param(Model, {}, id="model"),
    ),
)
def test_only_model_owned_serializers_exclude_fields(
    response_type: Any, expected: dict[str, int]
) -> None:
    factory = PydanticSerializer()
    serializer = factory(name="handler", options=[], response_type=response_type)

    schema = serializer.get_response_schema()
    value = serializer.response({"value": 1})

    assert schema is not None
    assert list(schema["properties"]) == list(expected)
    assert schema.get("required", []) == list(expected)
    assert json.loads(factory.encode(value)) == expected


@pydanticV1
@pytest.mark.parametrize(
    ("annotation", "expected"),
    (
        pytest.param(Parameter.empty, "1", id="unannotated"),
        pytest.param(int, 1, id="validated"),
    ),
)
def test_v1_response_schema_is_unsupported(annotation: Any, expected: Any) -> None:
    serializer = PydanticSerializer()(
        name="handler", options=[], response_type=annotation
    )

    with pytest.raises(NotImplementedError, match="Pydantic v2 or Msgspec"):
        serializer.get_response_schema()
    assert serializer.response("1") == expected


@pydanticV1
def test_v1_inspection_does_not_modify_dataclasses(provider: Provider) -> None:
    @dataclass
    class Result:
        value: int

    def handler() -> list[Result]:
        return [Result(42)]

    original = Result.__init__
    factory = PydanticSerializer()
    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None

    with pytest.raises(NotImplementedError, match="Pydantic v2 or Msgspec"):
        call.serializer.get_response_schema()
    assert Result.__init__ is original
    run = inject(serializer_cls=factory)(handler, model=call)
    assert run() == [Result(42)]
