import inspect
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol


class OptionItem:
    __slots__ = (
        "field_name",
        "field_type",
        "default_value",
        "kind",
        "source",
    )

    def __init__(
        self,
        field_name: str,
        field_type: Any,
        source: Any = None,
        default_value: Any = ...,
        kind: inspect._ParameterKind = inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ) -> None:
        self.field_name = field_name
        self.field_type = field_type
        self.default_value = default_value
        self.source = source
        self.kind = kind

    def __repr__(self) -> str:
        type_name = getattr(self.field_type, "__name__", str(self.field_type))
        content = f"{self.field_name}, type=`{type_name}`"
        if self.default_value is not Ellipsis:
            content = f"{content}, default=`{self.default_value}`"
        if self.source:
            content = f"{content}, source=`{self.source}`"
        return f"OptionItem[{content}]"


class Serializer(ABC):
    def __init__(
        self,
        *,
        name: str,
        options: list[OptionItem],
        response_type: Any,
    ):
        self.name = name
        self.options = {i.field_name: i for i in options}
        self.response_option = {
            "return": OptionItem(field_name="return", field_type=response_type),
        }

    def get_aliases(self) -> tuple[str, ...]:
        return ()

    def get_response_schema(self) -> dict[str, Any] | None:
        """Describe the declared result, or return None for an unannotated call.

        Custom serializers can omit schema support.
        """
        raise NotImplementedError

    @abstractmethod
    def __call__(self, call_kwargs: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def response(self, value: Any) -> Any:
        return value


@dataclass(frozen=True, slots=True)
class _ResponseAnnotation:
    value: Any

    def __deepcopy__(self, memo: dict[int, Any]) -> "_ResponseAnnotation":
        # Like the function itself, annotation metadata can own non-copyable
        # state (e.g. a bound validator with a lock). Only share this reference.
        return self


class _ResponseSchemaSerializer(Serializer):
    def __init__(self, *, name: str, options: list[OptionItem], response_type: Any):
        self._set_response_annotation(response_type)
        # Keep the 3.x runtime option unchanged for serializers without validation.
        super().__init__(
            name=name,
            options=options,
            response_type=None
            if response_type is inspect.Parameter.empty
            else response_type,
        )

    def _set_response_annotation(self, annotation: Any) -> None:
        self._response_annotation = _ResponseAnnotation(annotation)

    def get_response_schema(self) -> dict[str, Any] | None:
        annotation = self._response_annotation.value
        if annotation is inspect.Parameter.empty:
            return None
        return self._type_schema(annotation)

    @abstractmethod
    def _type_schema(self, annotation: Any) -> dict[str, Any]: ...


class SerializerProto(Protocol):
    def __call__(
        self,
        *,
        name: str,
        options: list[OptionItem],
        response_type: Any,
    ) -> Serializer: ...

    @staticmethod
    def encode(message: Any) -> bytes:
        return json.dumps(message).encode("utf-8")
