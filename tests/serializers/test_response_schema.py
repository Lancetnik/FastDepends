from collections.abc import Callable, Iterator
from inspect import Parameter
from typing import Any

import pytest
from dirty_equals import IsPartialDict

from fast_depends import Provider, inject
from fast_depends.core import build_call_model
from fast_depends.library.serializer import SerializerProto
from tests.library.test_serializer import EchoSerializerFactory
from tests.marks import HAS_PYDANTIC, msgspec, pydantic


@pytest.fixture(
    params=(
        pytest.param("pydantic", marks=pydantic),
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
    def unknown(): ...  # type: ignore[no-untyped-def]

    def nothing() -> None: ...

    def schema(fn: Callable[[], Any]) -> dict[str, Any] | None:
        call = build_call_model(
            fn,
            dependency_provider=Provider(),
            serializer_cls=factory,
            serialize_result=validate,
        )
        assert call.serializer is not None
        return call.serializer.get_response_schema()

    assert schema(nothing) == IsPartialDict(type="null")
    assert schema(unknown) is None


def test_generator_describes_yielded_value(factory: SerializerProto) -> None:
    def handler() -> Iterator[int]:
        yield 1

    call = build_call_model(
        handler,
        dependency_provider=Provider(),
        serializer_cls=factory,
        serialize_result=False,
    )
    assert call.serializer is not None
    assert call.serializer.get_response_schema() == IsPartialDict(type="integer")
    assert list(handler()) == [1]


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
