from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import AsyncExitStack, ExitStack
from inspect import Parameter, unwrap
from typing import (
    TYPE_CHECKING,
    Any,
)

import anyio

from fast_depends._compat import ExceptionGroup
from fast_depends.library.model import CustomField
from fast_depends.library.serializer import OptionItem, Serializer, SerializerProto
from fast_depends.utils import (
    async_map,
    is_async_gen_callable,
    is_coroutine_callable,
    is_gen_callable,
    run_async,
    solve_generator_async,
    solve_generator_sync,
)

from .json import JSONInput, prepare_json_call

if TYPE_CHECKING:
    from fast_depends.dependencies.provider import Key, Provider


class CallModel:
    __slots__ = (
        "call",
        "is_async",
        "is_generator",
        "params",
        "alias_arguments",
        "args_name",
        "positional_args",
        "kwargs_name",
        "keyword_args",
        "dependencies",
        "extra_dependencies",
        "custom_fields",
        "use_cache",
        "serializer",
        "dependency_provider",
        "serializer_cls",
        "_schema_custom_fields",
    )

    alias_arguments: tuple[str, ...]

    @property
    def call_name(self) -> str:
        call = unwrap(self.call)
        return getattr(call, "__name__", type(call).__name__)

    def prepare_json_call(self, *, embed: bool = False) -> Callable[..., Any] | None:
        """Prepare JSON input through normal dependency solving."""
        return prepare_json_call(self, embed)

    @property
    def flat_params(self) -> list[OptionItem]:
        params = list(self.params)
        for d in map(
            self.dependency_provider.get_dependant,
            (*self.dependencies.values(), *self.extra_dependencies),
        ):
            for p in d.flat_params:
                if p.field_name not in (i.field_name for i in params):
                    params.append(p)
        return params

    def __init__(
        self,
        *,
        call: Callable[..., Any],
        serializer: Serializer | None,
        params: tuple[OptionItem, ...],
        use_cache: bool,
        is_async: bool,
        is_generator: bool,
        args_name: str | None,
        kwargs_name: str | None,
        dependencies: dict[str, "Key"],
        extra_dependencies: Iterable["Key"],
        keyword_args: list[str],
        positional_args: list[str],
        custom_fields: dict[str, CustomField],
        dependency_provider: "Provider",
        serializer_cls: SerializerProto | None,
    ):
        self.call = call
        self.serializer = serializer

        if serializer is not None:
            self.alias_arguments = serializer.get_aliases()
        else:  # pragma: no cover
            self.alias_arguments = ()

        self.args_name = args_name
        self.keyword_args = tuple(keyword_args or ())
        self.kwargs_name = kwargs_name
        self.positional_args = tuple(positional_args or ())
        self.use_cache = use_cache
        self.is_async = (
            is_async or is_coroutine_callable(call) or is_async_gen_callable(call)
        )
        self.is_generator = (
            is_generator or is_gen_callable(call) or is_async_gen_callable(call)
        )

        self.dependencies = dependencies or {}
        self.extra_dependencies = tuple(extra_dependencies or ())
        self.custom_fields = custom_fields or {}

        self.params = params
        self.dependency_provider = dependency_provider
        self.serializer_cls = serializer_cls
        self._schema_custom_fields: tuple[OptionItem, ...] = ()

    def _solve(
        self,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        cache_dependencies: dict[Callable[..., Any], Any],
        embed: bool,
    ) -> Generator[
        tuple[
            tuple[Any, ...],
            dict[str, Any],
        ],
        Any,
        Any,
    ]:
        if self.use_cache and self.call in cache_dependencies:
            return cache_dependencies[self.call]

        kwargs = kwargs.copy()
        if (
            embed
            and args
            and self.params
            and self.params[0].kind
            in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
        ):
            # Consume the body even when a keyword overrides its value.
            name = self.params[0].field_name
            alias = name
            if self.serializer is not None and self.alias_arguments:
                aliases = zip(self.serializer.options, self.alias_arguments, strict=False)
                alias = dict(aliases).get(name, name)
            if name != alias and name in kwargs:
                kwargs[alias] = kwargs.pop(name)
            kwargs.setdefault(alias, args[0])
            args = args[1:]

        kw: dict[str, Any] = {}
        for arg in self.keyword_args:
            if (v := kwargs.pop(arg, Parameter.empty)) is not Parameter.empty:
                kw[arg] = v

        if self.kwargs_name in self.alias_arguments:
            kw[self.kwargs_name] = kwargs
        else:
            kw.update(kwargs)

        for arg in self.positional_args:
            if arg not in kw:
                if args:
                    kw[arg], args = args[0], args[1:]
                else:
                    break

        keyword_args: Iterable[str]
        if self.args_name in self.alias_arguments:
            kw[self.args_name] = args
            keyword_args = self.keyword_args

        else:
            keyword_args = self.keyword_args + self.positional_args
            for arg in keyword_args:
                if not args:
                    break

                if arg not in self.dependencies and arg not in kw:
                    kw[arg], args = args[0], args[1:]

        solved_kw: dict[str, Any]
        solved_kw = yield args, kw

        args_: Sequence[Any]
        if self.serializer is not None:
            if (
                isinstance(cache_dependencies, JSONInput)
                and cache_dependencies.model is self
            ):
                solved_kw.update(cache_dependencies.decoder(cache_dependencies.data))
            else:
                solved_kw.update(self.serializer(solved_kw))

        if self.args_name:
            args_ = (
                *map(solved_kw.pop, self.positional_args),
                *solved_kw.get(self.args_name, args),
            )
        else:
            args_ = ()

        kwargs_ = {arg: solved_kw.pop(arg) for arg in keyword_args if arg in solved_kw}
        if self.kwargs_name:
            kwargs_.update(solved_kw.get(self.kwargs_name, solved_kw))

        response = yield args_, kwargs_

        if not self.is_generator:
            response = self._cast_response(response)

        if self.use_cache:  # pragma: no branch
            cache_dependencies[self.call] = response

        return response

    def _cast_response(self, /, value: Any) -> Any:
        if self.serializer is not None:
            return self.serializer.response(value)
        return value

    def solve(
        self,
        /,
        *args: tuple[Any, ...],
        stack: ExitStack,
        cache_dependencies: dict[Callable[..., Any], Any],
        nested: bool = False,
        dependency_provider: "Provider | None" = None,
        **kwargs: dict[str, Any],
    ) -> Any:
        return self._solve_sync(
            args,
            kwargs,
            stack=stack,
            cache_dependencies=cache_dependencies,
            nested=nested,
            dependency_provider=dependency_provider,
        )

    def _solve_sync(
        self,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        stack: ExitStack,
        cache_dependencies: dict[Callable[..., Any], Any],
        nested: bool = False,
        dependency_provider: "Provider | None" = None,
        embed: bool = False,
    ) -> Any:
        cast_gen = self._solve(args, kwargs, cache_dependencies, embed)
        try:
            args, kwargs = next(cast_gen)
        except StopIteration as e:
            cached_value = e.value
            return cached_value

        if dependency_provider:
            provider = self.dependency_provider.merge(dependency_provider)
        else:
            provider = self.dependency_provider

        for dep in map(provider.get_dependant, self.extra_dependencies):
            dep._solve_sync(
                args,
                kwargs,
                stack=stack,
                cache_dependencies=cache_dependencies,
                nested=True,
                embed=embed,
            )

        for dep_arg, dep_key in self.dependencies.items():
            if dep_arg not in kwargs:
                kwargs[dep_arg] = provider.get_dependant(dep_key)._solve_sync(
                    args,
                    kwargs,
                    stack=stack,
                    cache_dependencies=cache_dependencies,
                    nested=True,
                    embed=embed,
                )

        if self.custom_fields:
            for custom in self.custom_fields.values():
                if custom.field:
                    custom.use_field(kwargs)
                else:
                    kwargs = custom.use(**kwargs)

        final_args, final_kwargs = cast_gen.send(kwargs)

        if self.is_generator and nested:
            response = solve_generator_sync(self.call, stack, *final_args, **final_kwargs)

        else:
            response = self.call(*final_args, **final_kwargs)

        try:
            cast_gen.send(response)
        except StopIteration as e:
            value = e.value

            if self.serializer is None or nested or not self.is_generator:
                return value

            else:
                return map(self._cast_response, value)

        raise AssertionError("unreachable")

    async def asolve(
        self,
        /,
        *args: tuple[Any, ...],
        stack: AsyncExitStack,
        cache_dependencies: dict[Callable[..., Any], Any],
        nested: bool = False,
        dependency_provider: "Provider | None" = None,
        **kwargs: dict[str, Any],
    ) -> Any:
        return await self._solve_async(
            args,
            kwargs,
            stack=stack,
            cache_dependencies=cache_dependencies,
            nested=nested,
            dependency_provider=dependency_provider,
        )

    async def _solve_async(
        self,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        stack: AsyncExitStack,
        cache_dependencies: dict[Callable[..., Any], Any],
        nested: bool = False,
        dependency_provider: "Provider | None" = None,
        embed: bool = False,
    ) -> Any:
        cast_gen = self._solve(args, kwargs, cache_dependencies, embed)
        try:
            args, kwargs = next(cast_gen)
        except StopIteration as e:
            cached_value = e.value
            return cached_value

        if dependency_provider:
            provider = self.dependency_provider.merge(dependency_provider)
        else:
            provider = self.dependency_provider

        for dep in map(provider.get_dependant, self.extra_dependencies):
            # TODO: run concurrently
            await dep._solve_async(
                args,
                kwargs,
                stack=stack,
                cache_dependencies=cache_dependencies,
                nested=True,
                embed=embed,
            )

        for dep_arg, dep_key in self.dependencies.items():
            if dep_arg not in kwargs:
                kwargs[dep_arg] = await provider.get_dependant(dep_key)._solve_async(
                    args,
                    kwargs,
                    stack=stack,
                    cache_dependencies=cache_dependencies,
                    nested=True,
                    embed=embed,
                )

        if self.custom_fields:
            custom_to_solve: list[CustomField] = []
            custom_to_schedule: list[CustomField] = []

            for custom in self.custom_fields.values():
                if custom.field:
                    custom_to_schedule.append(custom)
                else:
                    custom_to_solve.append(custom)

            if custom_to_schedule:
                try:
                    async with anyio.create_task_group() as tg:
                        for custom in custom_to_schedule:
                            tg.start_soon(run_async, custom.use_field, kwargs)

                except ExceptionGroup as exgr:
                    for ex in exgr.exceptions:  # pragma: no branch
                        raise ex from None

            for j in custom_to_solve:
                kwargs = await run_async(j.use, **kwargs)

        final_args, final_kwargs = cast_gen.send(kwargs)

        if self.is_generator and nested:
            response = await solve_generator_async(
                self.call, stack, *final_args, **final_kwargs
            )
        else:
            response = await run_async(self.call, *final_args, **final_kwargs)

        try:
            cast_gen.send(response)
        except StopIteration as e:
            value = e.value

            if self.serializer is None or nested or not self.is_generator:
                return value

            else:
                return async_map(self._cast_response, value)

        raise AssertionError("unreachable")
