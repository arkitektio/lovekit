"""A lovekit call goes through the client it is made on, and nothing else.

No server: the rath is a fake returning canned data.
"""

import importlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from koil import Koil
from pydantic import BaseModel, ConfigDict
from rath.origin import ContextBound, get_origin

from lovekit.api import schema
from lovekit.lovekit import Lovekit


class FakeRath:
    """Answers every query with the same canned stream, and remembers what was sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def _answer(self, variables: dict[str, Any]) -> SimpleNamespace:
        self.sent.append(variables)
        return SimpleNamespace(
            data={
                "stream": {
                    "id": "stream-1",
                    "__typename": "Stream",
                    "key": "camera",
                    "title": "Camera",
                    "kind": "VIDEO",
                    "description": None,
                    "agent": {
                        "id": "a-1",
                        "roomName": "agent-a-1",
                        "__typename": "Agent",
                    },
                }
            }
        )

    async def aquery(self, document: str, variables: dict[str, Any]) -> SimpleNamespace:
        return self._answer(variables)

    async def asubscribe(
        self, document: str, variables: dict[str, Any]
    ) -> AsyncIterator[SimpleNamespace]:
        yield self._answer(variables)


class BoundAgent(ContextBound):
    model_config = ConfigDict(frozen=True)
    id: str


class BoundStream(ContextBound):
    model_config = ConfigDict(frozen=True)
    id: str
    agent: BoundAgent


class GetBoundStream(BaseModel):
    """Shaped like a generated operation, with models that remember their origin."""

    stream: BoundStream

    class Arguments(BaseModel):
        id: str
        note: str | None = None

    class Meta:
        document = "query GetStream($id: ID!) { stream(id: $id) { id } }"


def client() -> Lovekit:
    """The real client over a fake transport (the field is typed LovekitRath)."""
    return Lovekit.model_construct(rath=FakeRath())


# --------------------------------------------------------------------------- #
# The client's own execute methods
# --------------------------------------------------------------------------- #


async def test_aexecute_goes_through_the_client_and_results_remember_it() -> None:
    mine, other = client(), client()

    result = await mine.aexecute(GetBoundStream, {"id": "stream-1"})

    assert (len(mine.rath.sent), len(other.rath.sent)) == (1, 0)
    origin = get_origin(result.stream.agent)
    assert origin is not None and origin.client is mine and origin.rath is mine.rath


def test_execute_goes_through_the_client() -> None:
    mine = client()
    with Koil():
        assert mine.execute(GetBoundStream, {"id": "stream-1"}).stream.id == "stream-1"
    assert len(mine.rath.sent) == 1


async def test_asubscribe_goes_through_the_client() -> None:
    mine = client()
    events = [e async for e in mine.asubscribe(GetBoundStream, {"id": "stream-1"})]
    assert [e.stream.id for e in events] == ["stream-1"]
    assert get_origin(events[0].stream).client is mine


async def test_unset_arguments_are_left_out() -> None:
    """The server applies its own default to what the caller did not set."""
    mine = client()
    await mine.aexecute(GetBoundStream, {"id": "stream-1"})
    assert mine.rath.sent == [{"id": "stream-1"}]


def test_a_declaration_goes_out_tagged_with_its_kind() -> None:
    """A stream input is sent under its kind, without what it left to the server."""
    from lovekit import (
        AudioStreamInput,
        AxisInput,
        AxisType,
        CalibrationInput,
        DataFormatInput,
        DataStreamInput,
        VideoStreamInput,
    )
    from lovekit.api.schema import DeclareStreamsMutation
    from lovekit.publish import setting

    spectrum = DataStreamInput(
        key="spectrum",
        format=DataFormatInput(
            dtype="float16",
            shape=(4,),
            axes=(AxisInput(name="w", type=AxisType.SPECTRUM),),
            calibration=(CalibrationInput(axis="w", unit="nm"),),
        ),
    )
    camera = VideoStreamInput(key="camera", max_framerate=10)
    variables = client()._serialize(
        DeclareStreamsMutation,
        {"input": {"streams": [spectrum, camera, AudioStreamInput(key="mic")]}},
    )

    streams = variables["input"]["streams"]
    assert streams[0]["data"]["format"]["calibration"] == ({"axis": "w", "unit": "nm"},)
    assert streams[1:] == (
        {"video": {"key": "camera", "maxFramerate": 10.0}},
        {"audio": {"key": "mic"}},
    )
    # What was left to the server is the schema's default here too.
    assert (setting(spectrum, "max_rate"), setting(camera, "max_framerate")) == (
        30.0,
        10.0,
    )


def test_the_executor_is_the_client_and_takes_nothing_else() -> None:
    import inspect

    mine = client()
    for fn in (mine.execute, mine.aexecute, mine.subscribe, mine.asubscribe):
        assert list(inspect.signature(fn).parameters) == ["operation", "variables"]


# --------------------------------------------------------------------------- #
# The generated operations are the client's methods
# --------------------------------------------------------------------------- #


async def test_a_generated_method_goes_through_its_own_client() -> None:
    mine, other = client(), client()

    stream = await mine.aget_stream("stream-1")

    assert isinstance(stream, schema.Stream) and stream.id == "stream-1"
    assert (len(mine.rath.sent), len(other.rath.sent)) == (1, 0)
    assert mine.rath.sent == [{"id": "stream-1"}]


def test_a_sync_generated_method_goes_through_its_own_client() -> None:
    mine = client()
    with Koil():
        assert mine.get_stream("stream-1").id == "stream-1"
    assert len(mine.rath.sent) == 1


def test_operations_are_methods_not_module_functions() -> None:
    assert issubclass(Lovekit, schema.LovekitApi)
    for name in ("aget_stream", "get_stream", "adeclare_streams", "list_streams"):
        assert callable(getattr(Lovekit, name))
        assert not hasattr(schema, name), f"{name} is still a module-level function"
    # livekit: to connect rooms, also through the mesh (the alias carries its node).
    assert set(Lovekit.model_fields) == {"rath", "livekit"}


def test_there_is_no_ambient_lookup_module() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("lovekit.vars")
