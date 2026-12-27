from collections.abc import Callable, Iterator
from copy import deepcopy
from inspect import Parameter
from threading import Lock
from typing import Annotated, Any

import pytest
from dirty_equals import IsPartialDict

from fast_depends import Provider, ValidationError, inject
from fast_depends.core import CallModel, build_call_model
from fast_depends.library.serializer import SerializerProto
from tests.library.test_serializer import EchoSerializerFactory
from tests.marks import HAS_PYDANTIC, msgspec, pydanticV2


@pytest.fixture(
    params=(
        pytest.param("pydantic", marks=pydanticV2),
        pytest.param("msgspec", marks=msgspec),
    )
)
def factory(request: pytest.FixtureRequest) -> SerializerProto:
    if request.param == "pydantic":
        from fast_depends.pydantic import PydanticSerializer

        return PydanticSerializer()
    from fast_depends.msgspec import MsgSpecSerializer

    return MsgSpecSerializer()


@pytest.mark.parametrize("validate", [True, False])
def test_inspection_does_not_change_runtime(
    factory: SerializerProto, validate: bool
) -> None:
    calls = []
    raw: list[Any] = ["1"]

    def handler() -> list[int]:
        calls.append(True)
        return raw

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=validate,
    )
    assert call.serializer is not None
    assert call.serializer.get_response_schema() == IsPartialDict(
        type="array", items={"type": "integer"}
    )
    assert not calls
    if not validate:
        assert call.serializer.response_option["return"].field_type is None
    run = inject(serializer_cls=factory)(handler, model=call)
    assert run() == ([1] if validate else ["1"])


@pytest.mark.parametrize("validate", [True, False])
def test_missing_and_explicit_none(factory: SerializerProto, validate: bool) -> None:
    def unknown():  # type: ignore[no-untyped-def]
        return 5

    def nothing() -> None:
        return 5  # type: ignore[return-value]

    def inspect_and_run(fn: Callable[[], Any], expected: Any) -> Any:
        call = build_call_model(
            fn,
            dependency_provider=Provider(),
            serializer_cls=factory,
            serialize_result=validate,
        )
        assert call.serializer is not None
        assert call.serializer.get_response_schema() == expected
        return inject(serializer_cls=factory)(fn, model=call)()

    assert inspect_and_run(unknown, None) == 5
    null = IsPartialDict(type="null")
    if validate:
        with pytest.raises(ValidationError):
            inspect_and_run(nothing, null)
    else:
        assert inspect_and_run(nothing, null) == 5


def test_decorator_inspects_unchecked_results(factory: SerializerProto) -> None:
    schemas = []
    raw: Any = "1"

    def inspect_model(call: CallModel) -> CallModel:
        assert call.serializer is not None
        schemas.append(call.serializer.get_response_schema())
        return call

    decorate = inject(serializer_cls=factory, cast_result=False, wrap_model=inspect_model)

    @decorate
    def handler() -> int:
        return raw  # type: ignore[no-any-return]

    @decorate
    def stream() -> Iterator[int]:
        yield raw

    assert schemas == [IsPartialDict(type="integer")] * 2
    assert handler() == "1"
    assert list(stream()) == ["1"]


@pytest.mark.parametrize("validate", [True, False])
def test_annotated_generator_describes_yielded_values(
    factory: SerializerProto, validate: bool
) -> None:
    raw: Any = "1"

    def stream() -> Annotated[Iterator[int], 42]:
        yield raw

    call = build_call_model(
        stream,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=validate,
    )
    assert call.serializer is not None
    assert call.serializer.get_response_schema() == {"type": "integer"}
    if validate:
        # The 3.x validator still receives the iterator annotation, not its item type.
        assert call.serializer.response_option["return"].field_type == Iterator[int]
    else:
        run = inject(serializer_cls=factory)(stream, model=call)
        assert list(run()) == ["1"]


def test_copy_preserves_annotation_without_copying_metadata(
    factory: SerializerProto,
) -> None:
    lock = Lock()

    def handler() -> Annotated[int, lock]:
        raise AssertionError

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=False,
    )
    clone = deepcopy(call)
    assert clone.serializer is not None and call.serializer is not None
    assert clone.serializer is not call.serializer
    assert clone.serializer.response_option is not call.serializer.response_option
    assert clone.serializer.get_response_schema() == IsPartialDict(type="integer")


def test_standalone_serializer(factory: SerializerProto) -> None:
    def schema(annotation: Any) -> dict[str, Any] | None:
        return factory(
            name="test", options=[], response_type=annotation
        ).get_response_schema()

    assert schema(Parameter.empty) is None
    assert schema(None) == IsPartialDict(type="null")
    any_schema = schema(Any)
    assert any_schema is not None and "type" not in any_schema


def test_unsupported_return_is_lazy(factory: SerializerProto) -> None:
    class Unsupported:
        pass

    def handler() -> Unsupported:
        return Unsupported()

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None
    errors: tuple[type[Exception], ...] = (TypeError, ValueError)
    if HAS_PYDANTIC:
        from fast_depends.pydantic._compat import PYDANTIC_V2

        if PYDANTIC_V2:
            from pydantic.errors import PydanticInvalidForJsonSchema

            errors += (PydanticInvalidForJsonSchema,)
    with pytest.raises(errors):
        call.serializer.get_response_schema()
    assert isinstance(inject(serializer_cls=factory)(handler, model=call)(), Unsupported)


def test_custom_serializer_keeps_factory_contract() -> None:
    def handler() -> str:
        raise AssertionError

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=EchoSerializerFactory(),
        serialize_result=False,
    )
    assert call.serializer is not None
    assert call.serializer.response_option["return"].field_type is Parameter.empty
    with pytest.raises(NotImplementedError):
        call.serializer.get_response_schema()
