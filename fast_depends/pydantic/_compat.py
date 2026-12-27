import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, create_model
from pydantic.version import VERSION as PYDANTIC_VERSION

__all__ = (
    "BaseModel",
    "create_model",
    "PYDANTIC_V2",
    "get_config_base",
    "ConfigDict",
    "TypeAdapter",
    "PydanticUserError",
    "dump_json",
)


json_dumps: Callable[..., bytes]
orjson: Any
ujson: Any

try:
    import orjson as orjson_
except ImportError:
    orjson = None
else:
    orjson = orjson_

try:
    import ujson as ujson_
except ImportError:
    ujson = None
else:
    ujson = ujson_

if orjson:
    json_loads = orjson.loads
    json_dumps = orjson.dumps

elif ujson:
    json_loads = ujson.loads

    def json_dumps(*a: Any, **kw: Any) -> bytes:
        return ujson.dumps(*a, **kw).encode()  # type: ignore[no-any-return]

else:
    json_loads = json.loads

    def json_dumps(*a: Any, **kw: Any) -> bytes:
        return json.dumps(*a, **kw).encode()


PYDANTIC_V2 = PYDANTIC_VERSION.startswith("2.")

default_pydantic_config = {"arbitrary_types_allowed": True}

# isort: off
if TYPE_CHECKING or PYDANTIC_V2:
    from pydantic import ConfigDict, TypeAdapter
    from pydantic.fields import FieldInfo
    from pydantic.errors import PydanticUserError
    from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
    from pydantic_core import to_json

    def _generic_field(field: dict[str, Any]) -> dict[str, Any]:
        # A plain dict/dataclass has no attached serializer to exclude fields.
        return {
            key: value
            for key, value in field.items()
            if not key.startswith("serialization_exclude")
        }

    class _ResponseSchema(GenerateJsonSchema):
        """Describe generic encoding of validated values, without a TypeAdapter."""

        _model_serializer = False
        _generic_refs: frozenset[str] = frozenset()

        @property
        def _config(self) -> Any:
            # Plain values reach to_json() without the adapter's or a
            # TypedDict's ser_json_* settings. Models use their own encoder.
            config = super()._config
            if self._model_serializer or not config.config_dict:
                return config
            return type(config)(
                {
                    key: value
                    for key, value in config.config_dict.items()
                    if not key.startswith("ser_json_")
                }
            )

        def _get_alias_name(self, field: Any, name: str) -> str:
            if self._model_serializer:
                return super()._get_alias_name(field, name)
            # Plain dicts/dataclasses retain Python names after validation.
            return name

        @staticmethod
        def _generic_ref(ref: str) -> str:
            name, separator, identifier = ref.partition(":")
            return f"{name}__fast_depends_generic{separator}{identifier}"

        def generate_inner(self, schema: Any) -> JsonSchemaValue:
            if self._model_serializer:
                return super().generate_inner(schema)

            cls = schema.get("cls")
            if schema["type"] in ("model", "dataclass") and hasattr(
                cls, "__pydantic_serializer__"
            ):
                # Models carry their own serializer into to_json(); an outer
                # Annotated serializer belongs only to the discarded adapter.
                self._model_serializer = True
                try:
                    return super().generate_inner(cls.__pydantic_core_schema__)
                finally:
                    self._model_serializer = False

            if schema["type"] == "typed-dict":
                fields = {k: _generic_field(v) for k, v in schema["fields"].items()}
                schema = {**schema, "fields": fields}
            elif schema["type"] == "dataclass-args":
                schema = {
                    **schema,
                    "fields": [_generic_field(v) for v in schema["fields"]],
                }

            if schema["type"] == "definitions":
                # Mutually recursive definitions may refer to a later entry.
                self._generic_refs |= {
                    definition["ref"]
                    for definition in schema["definitions"]
                    if not (
                        definition["type"] in ("model", "dataclass")
                        and hasattr(definition.get("cls"), "__pydantic_serializer__")
                    )
                }

            if "ref" in schema:
                schema = schema.copy()
                ref = schema["ref"]
                self._generic_refs |= {ref}
                # The same named type can also occur inside a model, whose
                # serializer applies its own aliases and JSON formats.
                schema["ref"] = self._generic_ref(ref)
            elif (
                schema["type"] == "definition-ref"
                and schema["schema_ref"] in self._generic_refs
            ):
                schema = schema.copy()
                schema["schema_ref"] = self._generic_ref(schema["schema_ref"])

            if "serialization" in schema:
                schema = schema.copy()
                schema.pop("serialization")
            return super().generate_inner(schema)

    def model_schema(model: type[BaseModel]) -> dict[str, Any]:
        schema: dict[str, Any] = model.model_json_schema()
        return schema

    def type_schema(annotation: Any, config: ConfigDict) -> dict[str, Any]:
        adapter = get_type_adapter(annotation, config)
        schema: dict[str, Any] = adapter.json_schema(
            mode="serialization", schema_generator=_ResponseSchema
        )
        return schema

    def get_config_base(config_data: ConfigDict | None = None) -> ConfigDict:
        return config_data or ConfigDict(**default_pydantic_config)  # type: ignore[typeddict-item]

    def get_aliases(model: type[BaseModel]) -> tuple[str, ...]:
        return tuple(f.alias or name for name, f in get_model_fields(model).items())

    def get_model_fields(model: type[BaseModel] | BaseModel) -> dict[str, FieldInfo]:
        fields: dict[str, FieldInfo] | None = getattr(model, "__pydantic_fields__", None)

        if fields is not None:
            return fields

        # Deprecated in Pydantic V2.11 to be removed in V3.0.
        model_fields: dict[str, FieldInfo] = model.model_fields
        return model_fields

    def dump_json(data: Any) -> bytes:
        return to_json(data)

else:
    from dataclasses import is_dataclass
    from typing import Annotated, TypeVar, get_args, get_origin, get_type_hints
    from typing_extensions import is_typeddict
    from pydantic.config import get_config, ConfigDict, BaseConfig
    from pydantic.fields import ModelField, FieldInfo
    from pydantic.json import pydantic_encoder

    TypeAdapter = None  # type: ignore[assignment, misc]
    PydanticUserError = Exception  # type: ignore[assignment, misc]

    def get_config_base(config_data: ConfigDict | None = None) -> type[BaseConfig]:  # type: ignore[misc]
        return get_config(config_data or ConfigDict(**default_pydantic_config))  # type: ignore[typeddict-item, no-any-return]

    def model_schema(model: type[BaseModel]) -> dict[str, Any]:
        return model.schema()

    def _check_dataclasses(annotation: Any, seen: set[int]) -> None:
        # V1 installs validators on the original stdlib dataclass (including
        # its __init__) even for a throwaway model. Never mutate user classes
        # for inspection, not even temporarily or through a nested field.
        if id(annotation) in seen:
            return
        seen.add(id(annotation))
        if is_dataclass(annotation) and not hasattr(annotation, "__pydantic_model__"):
            raise TypeError(
                "Pydantic v1 cannot safely inspect stdlib dataclass responses"
            )
        if isinstance(annotation, TypeVar):
            args = annotation.__constraints__ or (annotation.__bound__,)
        elif hasattr(annotation, "__supertype__"):
            args = (annotation.__supertype__,)
        elif is_typeddict(annotation) or (
            isinstance(annotation, type)
            and issubclass(annotation, tuple)
            and hasattr(annotation, "_fields")
        ):
            args = tuple(get_type_hints(annotation).values())
        elif get_origin(annotation) is Annotated:
            args = get_args(annotation)[:1]
        else:
            args = get_args(annotation)
        for arg in args:
            _check_dataclasses(arg, seen)

    def type_schema(annotation: Any, config: type[BaseConfig]) -> dict[str, Any]:  # type: ignore[misc]
        _check_dataclasses(annotation, set())
        model: type[BaseModel] = create_model(  # type: ignore[call-overload]
            "ResponseModel",
            __config__=config,
            __root__=(type(None) if annotation is None else annotation, ...),
        )
        # pydantic_encoder uses field names when encoding model instances.
        return model.schema(by_alias=False)

    def get_aliases(model: type[BaseModel]) -> tuple[str, ...]:
        return tuple(f.alias or name for name, f in model.__fields__.items())

    def get_model_fields(model: type[BaseModel]) -> dict[str, ModelField]:  # type: ignore[misc]
        return model.__fields__  # type: ignore[return-value]

    def dump_json(data: Any) -> bytes:
        return json_dumps(data, default=pydantic_encoder)


def get_type_adapter(annotation: Any, config: ConfigDict) -> "TypeAdapter[Any]":
    # Model-like types own their config and reject an adapter-level override.
    try:
        return TypeAdapter(annotation, config=config)
    except PydanticUserError:
        return TypeAdapter(annotation)
