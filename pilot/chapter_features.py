from typing import Literal

from pydantic import JsonValue

from .corpus import PilotError
from .lab_support import initialize
from .resource_client import ResourceClient
from .resources import course_catalog, quiz_resource
from .schemas import ErrorOut, StrictModel


MCP_TOOLS = []


class InspectIn(StrictModel):
    server: Literal["course", "quiz"] = "quiz"
    fixture: Literal["base", "forbidden", "malformed", "timeout"] = "base"


class InspectOut(StrictModel):
    status: Literal["completed", "failed", "denied"]
    reason_code: str
    server: Literal["course", "quiz"]
    discovered: list[str]
    uri: str | None = None
    payload: dict[str, JsonValue] | None = None
    trace: list[str]


async def inspect_resource(store, client, request):
    if request.server == "course" and request.fixture != "base":
        return InspectOut(status="denied", reason_code="FIXTURE_REQUIRES_QUIZ",
                          server=request.server, discovered=[], trace=["admission"])
    expected = course_catalog(store) if request.server == "course" else quiz_resource(store)
    try:
        payload, discovered, uri = await client.fetch(request.server, request.fixture)
    except PilotError as exc:
        return InspectOut(status="failed", reason_code=exc.code, server=request.server,
                          discovered=[], trace=["admitted", "native-mcp-attempted"])
    if payload != expected:
        raise PilotError("MCP_PAYLOAD_INVALID")
    return InspectOut(status="completed", reason_code="RESOURCE_VERIFIED", server=request.server,
                      discovered=discovered, uri=uri, payload=payload,
                      trace=["admitted", "initialized", "discovered", "read", "source-verified"])


def register(app, database, compare_handler, feature_tools):
    @app.post("/mcp/inspect", response_model=InspectOut,
              responses={503: {"model": ErrorOut}})
    async def resource(request: InspectIn):
        """Perform actual native resource discovery/read; quiz scope is checked by its own server."""
        return await inspect_resource(database(), feature_tools or ResourceClient(), request)
