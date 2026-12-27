from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from functools import partial
from threading import Lock
from typing import Annotated, Any, NamedTuple

import pytest

from fast_depends import Provider, ValidationError, inject
from fast_depends.core import CallModel, build_call_model
from fast_depends.library.serializer import SerializerProto
from tests.marks import msgspec, pydanticV2


class Backend(NamedTuple):
    factory: SerializerProto
    positive: Any
    schema_error: type[Exception]


@pytest.fixture(
    params=(
        pytest.param("pydantic", marks=pydanticV2),
        pytest.param("msgspec", marks=msgspec),
    )
)
def backend(request: pytest.FixtureRequest) -> Backend:
    if request.param == "pydantic":
        from pydantic import Field
        from pydantic.errors import PydanticInvalidForJsonSchema

        from fast_depends.pydantic import PydanticSerializer

        return Backend(PydanticSerializer(), Field(gt=0), PydanticInvalidForJsonSchema)

    from msgspec import Meta

    from fast_depends.msgspec import MsgSpecSerializer

    return Backend(MsgSpecSerializer(), Meta(gt=0), TypeError)


@pytest.fixture
def build_model(backend: Backend, provider: Provider) -> partial[CallModel]:
    return partial(
        build_call_model, dependency_provider=provider, serializer_cls=backend.factory
    )


def run(call: CallModel) -> Any:
    return inject(serializer_cls=call.serializer_cls)(call.call, model=call)()


@pytest.mark.parametrize(
    ("serialize_result", "field_type", "expected"),
    (
        pytest.param(True, list[int], [1], id="validated"),
        pytest.param(False, None, ["1"], id="unchecked"),
    ),
)
def test_inspection_preserves_result_validation(
    build_model: partial[CallModel],
    serialize_result: bool,
    field_type: Any,
    expected: list[Any],
) -> None:
    calls = []

    def handler() -> list[int]:
        calls.append(True)
        return ["1"]  # type: ignore[list-item]

    call = build_model(handler, serialize_result=serialize_result)
    assert call.serializer is not None

    schema = call.serializer.get_response_schema()

    assert schema == {"type": "array", "items": {"type": "integer"}}
    assert not calls
    assert call.serializer.response_option["return"].field_type == field_type
    assert run(call) == expected


@pytest.mark.parametrize(
    "serialize_result", (True, False), ids=("validated", "unchecked")
)
def test_unannotated_response(
    build_model: partial[CallModel], serialize_result: bool
) -> None:
    def handler():  # type: ignore[no-untyped-def]
        return 5

    call = build_model(handler, serialize_result=serialize_result)
    assert call.serializer is not None

    assert call.serializer.get_response_schema() is None
    assert run(call) == 5


@pytest.mark.parametrize(
    ("serialize_result", "expectation"),
    (
        pytest.param(True, pytest.raises(ValidationError), id="validated"),
        pytest.param(False, nullcontext(), id="unchecked"),
    ),
)
def test_none_response(
    build_model: partial[CallModel],
    serialize_result: bool,
    expectation: AbstractContextManager[Any],
) -> None:
    def handler() -> None:
        return 5  # type: ignore[return-value]

    call = build_model(handler, serialize_result=serialize_result)
    assert call.serializer is not None

    assert call.serializer.get_response_schema() == {"type": "null"}
    with expectation:
        assert run(call) == 5


def test_any_response(backend: Backend) -> None:
    serializer = backend.factory(name="handler", options=[], response_type=Any)

    assert serializer.get_response_schema() == {}


def test_unsupported_response_type(
    backend: Backend, build_model: partial[CallModel]
) -> None:
    class Unsupported:
        pass

    raw = object()

    def handler() -> Unsupported:
        return raw  # type: ignore[return-value]

    call = build_model(handler, serialize_result=False)
    assert call.serializer is not None

    with pytest.raises(backend.schema_error, match="Unsupported"):
        call.serializer.get_response_schema()
    assert run(call) is raw


def test_decorator_exposes_unchecked_response(
    backend: Backend, provider: Provider
) -> None:
    schemas = []

    def inspect_model(call: CallModel) -> CallModel:
        assert call.serializer is not None
        schemas.append(call.serializer.get_response_schema())
        return call

    decorate = inject(
        serializer_cls=backend.factory,
        dependency_provider=provider,
        cast_result=False,
        wrap_model=inspect_model,
    )

    @decorate
    def handler() -> int:
        return "1"  # type: ignore[return-value]

    @decorate
    def stream() -> Iterator[str]:
        yield 2  # type: ignore[misc]

    @decorate
    def annotated() -> Annotated[Iterator[bool], 42]:
        yield "false"  # type: ignore[misc]

    assert schemas == [{"type": "integer"}, {"type": "string"}, {"type": "boolean"}]
    assert handler() == "1"
    assert list(stream()) == [2]
    assert list(annotated()) == ["false"]


def test_annotated_iterator_without_item_type(build_model: partial[CallModel]) -> None:
    def stream() -> Annotated[Iterator, 42]:  # type: ignore[type-arg]
        yield iter([1])

    call = build_model(stream)
    assert call.serializer is not None

    assert call.serializer.get_response_schema() is None
    assert list(next(run(call))) == [1]


def test_annotated_iterator_preserves_3x_validation(
    build_model: partial[CallModel],
) -> None:
    def stream() -> Annotated[Iterator[int], 42]:
        yield 1

    call = build_model(stream)
    assert call.serializer is not None

    assert call.serializer.get_response_schema() == {"type": "integer"}
    # 3.x validates each item against Iterator[int], even though the schema is for int.
    with pytest.raises(ValidationError):
        list(run(call))


@pytest.mark.parametrize(
    ("serialize_result", "expected"),
    (pytest.param(True, [1], id="validated"), pytest.param(False, ["1"], id="unchecked")),
)
def test_annotated_yield_type(
    backend: Backend,
    build_model: partial[CallModel],
    serialize_result: bool,
    expected: list[Any],
) -> None:
    # FastDepends also accepts the yielded type directly instead of Iterator[T].
    def stream() -> Annotated[int, backend.positive]:  # type: ignore[misc]
        yield "1"  # pyright: ignore[reportReturnType]

    call = build_model(stream, serialize_result=serialize_result)
    assert call.serializer is not None

    assert call.serializer.get_response_schema() == {
        "type": "integer",
        "exclusiveMinimum": 0,
    }
    assert list(run(call)) == expected


def test_copy_preserves_annotation_without_copying_metadata(
    backend: Backend, build_model: partial[CallModel]
) -> None:
    lock = Lock()

    def handler() -> Annotated[int, lock, backend.positive]:
        raise AssertionError("unreachable")

    call = build_model(handler, serialize_result=False)
    assert call.serializer is not None

    clone = deepcopy(call)

    assert clone.serializer is not None
    assert clone.serializer is not call.serializer
    assert clone.serializer.response_option is not call.serializer.response_option
    assert clone.serializer.get_response_schema() == {
        "type": "integer",
        "exclusiveMinimum": 0,
    }
