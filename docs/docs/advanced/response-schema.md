# Response JSON Schema

Starting with FastDepends 3.1, a call's serializer can describe the declared
result without running the function or its dependencies. Use this to document
an operation even when you don't want to validate its result.

```python
from fast_depends import Provider
from fast_depends.core import build_call_model
from fast_depends.pydantic import PydanticSerializer


def search(query: str) -> list[int]:
    return [1, 2]


call = build_call_model(
    search,
    dependency_provider=Provider(),
    serializer_cls=PydanticSerializer(),
    serialize_result=False,
)
assert call.serializer is not None
schema = call.serializer.get_response_schema()
assert schema is not None
assert schema["type"] == "array"
assert schema["items"] == {"type": "integer"}
```

`MsgSpecSerializer()` from `fast_depends.msgspec` supports the same method.
Keep the backend's `definitions` or `$defs` with the schema: even its root
may be a `$ref`.

* A missing return annotation gives `None`. An explicit `-> None` gives a
  schema for `null`. For generators the annotation describes the yielded value.
* `serialize_result=False` (or `cast_result=False` on `inject`) leaves the result
  unchecked. The schema describes the declaration, not a guarantee about the
  returned value. Inspecting it does not enable validation or change encoding.
* FastDepends 3.x uses generic encoding. For example, Pydantic 2 models carry
  their own serializers, but a `PlainSerializer` attached only to an `int`
  return annotation does not turn the encoded integer into a string. Factory
  `ser_json_*` settings do not configure the generic encoder. Top-level `bytes`
  pass through unchanged (`format: binary`); nested bytes use the backend's
  JSON representation.
* Unsupported types can raise a backend error when you request the schema.
  Pydantic 1 can replace a standard-library dataclass's constructor while
  building a model. Inspection raises `TypeError` for such unprocessed
  dataclasses, including nested ones, rather than modifying application code.
  Use a Pydantic model, Pydantic 2 or Msgspec for those schemas.
  Custom serializers that don't implement this method raise `NotImplementedError`.
  Without a serializer, `call.serializer` is `None`.
