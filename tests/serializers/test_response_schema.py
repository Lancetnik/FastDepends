from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from inspect import Parameter
from threading import Lock
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from dirty_equals import IsPartialDict

from fast_depends import Provider, ValidationError, inject
from fast_depends.core import CallModel, build_call_model
from fast_depends.library.serializer import SerializerProto
from tests.marks import HAS_MSGSPEC, HAS_PYDANTIC, msgspec, pydanticV2

if TYPE_CHECKING or HAS_PYDANTIC:
    from fast_depends.pydantic import PydanticSerializer

if TYPE_CHECKING or HAS_MSGSPEC:
    from fast_depends.msgspec import MsgSpecSerializer


@pytest.fixture(
    params=(
        pytest.param("pydantic", marks=pydanticV2),
        pytest.param("msgspec", marks=msgspec),
    )
)
def serializer_factory(request: pytest.FixtureRequest) -> SerializerProto:
    if request.param == "pydantic":
        return PydanticSerializer()
    return MsgSpecSerializer()


@pytest.mark.parametrize(
    ("serialize_result", "field_type", "expected"),
    (
        pytest.param(True, list[int], [1], id="validated"),
        pytest.param(False, None, ["1"], id="unchecked"),
    ),
)
def test_inspection_preserves_result_validation(
    serializer_factory: SerializerProto,
    provider: Provider,
    serialize_result: bool,
    field_type: Any,
    expected: list[Any],
) -> None:
    calls = []

    def handler() -> list[int]:
        calls.append(True)
        return ["1"]  # type: ignore[list-item]

    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=serializer_factory,
        serialize_result=serialize_result,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == IsPartialDict(type="array", items={"type": "integer"})
    assert not calls
    assert call.serializer.response_option["return"].field_type == field_type
    run = inject(serializer_cls=serializer_factory)(handler, model=call)
    assert run() == expected


@pytest.mark.parametrize(
    "serialize_result", (True, False), ids=("validated", "unchecked")
)
def test_unannotated_response(
    serializer_factory: SerializerProto, provider: Provider, serialize_result: bool
) -> None:
    def handler():  # type: ignore[no-untyped-def]
        return 5

    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=serializer_factory,
        serialize_result=serialize_result,
    )
    assert call.serializer is not None

    assert call.serializer.get_response_schema() is None
    run = inject(serializer_cls=serializer_factory)(handler, model=call)
    assert run() == 5


@pytest.mark.parametrize(
    ("serialize_result", "expectation"),
    (
        pytest.param(True, pytest.raises(ValidationError), id="validated"),
        pytest.param(False, nullcontext(), id="unchecked"),
    ),
)
def test_none_response(
    serializer_factory: SerializerProto,
    provider: Provider,
    serialize_result: bool,
    expectation: AbstractContextManager[Any],
) -> None:
    def handler() -> None:
        return 5  # type: ignore[return-value]

    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=serializer_factory,
        serialize_result=serialize_result,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == {"type": "null"}
    run = inject(serializer_cls=serializer_factory)(handler, model=call)
    with expectation:
        assert run() == 5


def test_decorator_exposes_unchecked_response(
    serializer_factory: SerializerProto, provider: Provider
) -> None:
    schemas = []

    def inspect_model(call: CallModel) -> CallModel:
        assert call.serializer is not None
        schemas.append(call.serializer.get_response_schema())
        return call

    decorate = inject(
        serializer_cls=serializer_factory,
        dependency_provider=provider,
        cast_result=False,
        wrap_model=inspect_model,
    )

    @decorate
    def handler() -> int:
        return "1"  # type: ignore[return-value]

    @decorate
    def stream() -> Iterator[int]:
        yield "1"  # type: ignore[misc]

    annotated = decorate(annotated_stream)

    assert schemas == [{"type": "integer"}] * 3
    assert handler() == "1"
    assert list(stream()) == ["1"]
    assert list(annotated()) == ["1"]


def annotated_stream() -> Annotated[Iterator[int], 42]:
    yield "1"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("serialize_result", "field_type"),
    (
        pytest.param(True, Iterator[int], id="validated"),
        pytest.param(False, None, id="unchecked"),
    ),
)
def test_annotated_generator_response(
    serializer_factory: SerializerProto,
    provider: Provider,
    serialize_result: bool,
    field_type: Any,
) -> None:
    call = build_call_model(
        annotated_stream,
        dependency_provider=provider,
        serializer_cls=serializer_factory,
        serialize_result=serialize_result,
    )
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == {"type": "integer"}
    # The 3.x validator still receives the iterator annotation, not its item type.
    assert call.serializer.response_option["return"].field_type == field_type


def test_copy_preserves_annotation_without_copying_metadata(
    serializer_factory: SerializerProto, provider: Provider
) -> None:
    lock = Lock()

    def handler() -> Annotated[int, lock]:
        raise AssertionError("unreachable")

    call = build_call_model(
        handler,
        dependency_provider=provider,
        serializer_cls=serializer_factory,
        serialize_result=False,
    )
    assert call.serializer is not None

    clone = deepcopy(call)

    assert clone.serializer is not None
    assert clone.serializer is not call.serializer
    assert clone.serializer.response_option is not call.serializer.response_option
    assert clone.serializer.get_response_schema() == {"type": "integer"}


@pytest.mark.parametrize(
    ("response_type", "expected"),
    (
        pytest.param(Parameter.empty, None, id="unannotated"),
        pytest.param(None, {"type": "null"}, id="none"),
        pytest.param(Any, {}, id="any"),
    ),
)
def test_standalone_serializer(
    serializer_factory: SerializerProto,
    response_type: Any,
    expected: dict[str, Any] | None,
) -> None:
    serializer = serializer_factory(
        name="handler", options=[], response_type=response_type
    )

    schema = serializer.get_response_schema()

    assert schema == expected
