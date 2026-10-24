"""Real stdio server. All changing state is process-local, synthetic and bounded."""

import base64
import json
import os

import anyio
import jsonschema
from mcp import McpError, types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server

from advanced.common import (
    ELICIT_MESSAGE,
    ELICIT_SCHEMA,
    EMPTY_SCHEMA,
    RESOURCE_URI,
    ROOT_URI,
    SAMPLE_RESPONSE,
    SAMPLE_TEXT,
)

TOOL_NAMES = ("sample", "elicit", "roots", "work", "publish", "state")
PAGE_SIZE = 2
MAX_REVISIONS = 8


def invalid(message):
    raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message=message))


def cursor_for(kind, revision, offset):
    return base64.urlsafe_b64encode(f"{kind}:{revision}:{offset}".encode()).decode()


def page(items, kind, revision, cursor):
    offset = 0
    if cursor is not None:
        if not isinstance(cursor, str) or len(cursor) > 128:
            invalid("invalid cursor")
        valid = {cursor_for(kind, revision, n): n for n in range(PAGE_SIZE, len(items), PAGE_SIZE)}
        if cursor not in valid:
            invalid("unknown, cross-catalog or stale cursor")
        offset = valid[cursor]
    end = offset + PAGE_SIZE
    return items[offset:end], cursor_for(kind, revision, end) if end < len(items) else None


def make_server():
    app = Server("bounded-advanced-mcp", version="1.0.0")
    state = {
        "revision": 0,
        "subscriptions": set(),
        "active": 0,
        "completed": 0,
        "cancelled": 0,
        "roots_changes": 0,
    }

    def catalog(kind):
        revision = state["revision"]
        if kind == "tools":
            return [
                types.Tool(name=name, description=f"Synthetic {name}; revision {revision}", inputSchema=EMPTY_SCHEMA)
                for name in TOOL_NAMES
            ]
        if kind == "resources":
            return [
                types.Resource(uri=f"lab://lessons/{n}", name=f"Lesson {n}", description=f"Revision {revision}", mimeType="text/plain")
                for n in range(3)
            ]
        return [
            types.Prompt(name=f"lesson-{n}", description=f"Synthetic prompt {n}; revision {revision}")
            for n in range(3)
        ]

    async def list_tools(req):
        items, cursor = page(catalog("tools"), "tools", state["revision"], req.params.cursor if req.params else None)
        return types.ServerResult(types.ListToolsResult(tools=items, nextCursor=cursor))

    async def list_resources(req):
        items, cursor = page(catalog("resources"), "resources", state["revision"], req.params.cursor if req.params else None)
        return types.ServerResult(types.ListResourcesResult(resources=items, nextCursor=cursor))

    async def list_prompts(req):
        items, cursor = page(catalog("prompts"), "prompts", state["revision"], req.params.cursor if req.params else None)
        return types.ServerResult(types.ListPromptsResult(prompts=items, nextCursor=cursor))

    app.request_handlers[types.ListToolsRequest] = list_tools
    app.request_handlers[types.ListResourcesRequest] = list_resources
    app.request_handlers[types.ListPromptsRequest] = list_prompts

    @app.read_resource()
    async def read_resource(uri):
        if str(uri) not in {f"lab://lessons/{n}" for n in range(3)}:
            invalid("unknown synthetic resource")
        from mcp.server.lowlevel.helper_types import ReadResourceContents

        return [ReadResourceContents(content=f"Synthetic lesson; revision {state['revision']}", mime_type="text/plain")]

    @app.get_prompt()
    async def get_prompt(name, arguments):
        if name not in {f"lesson-{n}" for n in range(3)} or arguments:
            invalid("unknown prompt or unsupported arguments")
        return types.GetPromptResult(
            messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=SAMPLE_TEXT))]
        )

    @app.subscribe_resource()
    async def subscribe(uri):
        if str(uri) != RESOURCE_URI:
            invalid("only the primary synthetic resource is subscribable")
        state["subscriptions"].add(str(uri))

    @app.unsubscribe_resource()
    async def unsubscribe(uri):
        if str(uri) != RESOURCE_URI:
            invalid("unknown subscription")
        state["subscriptions"].discard(str(uri))

    async def roots_changed(_notification):
        state["roots_changes"] = min(state["roots_changes"] + 1, 16)

    app.notification_handlers[types.RootsListChangedNotification] = roots_changed

    def require(capability):
        if not app.request_context.session.check_client_capability(capability):
            raise ValueError("required client capability not negotiated")

    async def run_tool(name):
        session = app.request_context.session
        if name == "sample":
            require(types.ClientCapabilities(sampling=types.SamplingCapability()))
            with anyio.fail_after(2):
                result = await session.create_message(
                    [types.SamplingMessage(role="user", content=types.TextContent(type="text", text=SAMPLE_TEXT))],
                    max_tokens=32,
                    include_context="none",
                    related_request_id=app.request_context.request_id,
                )
            if (
                result.role != "assistant"
                or result.model != "local-fake-no-inference"
                or not isinstance(result.content, types.TextContent)
                or result.content.text != SAMPLE_RESPONSE
                or result.stopReason != "endTurn"
            ):
                raise ValueError("unexpected sampling response; no inference was performed")
            return {"source": "local-fake-no-inference", "text": result.content.text}
        if name == "elicit":
            require(types.ClientCapabilities(elicitation=types.ElicitationCapability()))
            with anyio.fail_after(2):
                result = await session.elicit(
                    ELICIT_MESSAGE, ELICIT_SCHEMA, related_request_id=app.request_context.request_id
                )
            if result.action != "accept":
                raise ValueError(f"elicitation {result.action}; no selection applied")
            jsonschema.validate(result.content, ELICIT_SCHEMA)
            return {"synthetic_level": result.content["level"]}
        if name == "roots":
            require(types.ClientCapabilities(roots=types.RootsCapability()))
            with anyio.fail_after(2):
                result = await session.list_roots()
            if len(result.roots) > 1 or any(str(root.uri) != ROOT_URI for root in result.roots):
                raise ValueError("unexpected roots; no filesystem access allowed")
            return {"roots": [str(root.uri) for root in result.roots], "filesystem_access": False}
        if name == "work":
            if state["active"]:
                raise ValueError("only one synthetic work request at a time")
            state["active"] = 1
            finished = False
            try:
                meta = app.request_context.meta
                for step in range(1, 9):
                    if meta is not None and meta.progressToken is not None:
                        await session.send_progress_notification(meta.progressToken, step, total=8, message="Synthetic step")
                    await anyio.sleep(0.05)
                finished = True
                return {"steps": 8}
            finally:
                state["active"] = 0
                state["completed" if finished else "cancelled"] += 1
        if name == "publish":
            if state["revision"] >= MAX_REVISIONS:
                raise ValueError("synthetic revision budget exhausted")
            state["revision"] += 1
            if RESOURCE_URI in state["subscriptions"]:
                await session.send_resource_updated(RESOURCE_URI)
            await session.send_resource_list_changed()
            await session.send_tool_list_changed()
            await session.send_prompt_list_changed()
            return {"revision": state["revision"]}
        if name == "state":
            return {**state, "subscriptions": sorted(state["subscriptions"]), "pid": os.getpid()}
        raise ValueError("unknown tool")

    async def call_tool(req):
        try:
            if req.params.name not in TOOL_NAMES:
                raise ValueError("unknown tool")
            jsonschema.validate(req.params.arguments if req.params.arguments is not None else {}, EMPTY_SCHEMA)
            result = await run_tool(req.params.name)
            return types.ServerResult(types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(result))],
                structuredContent=result,
                isError=False,
            ))
        except Exception as exc:
            # Cancellation is a BaseException, so it propagates into the SDK's request scope.
            message = str(exc)[:240] or type(exc).__name__
            return types.ServerResult(types.CallToolResult(
                content=[types.TextContent(type="text", text=message)], isError=True
            ))

    app.request_handlers[types.CallToolRequest] = call_tool
    return app


async def main():
    app = make_server()
    options = app.create_initialization_options(
        notification_options=NotificationOptions(prompts_changed=True, resources_changed=True, tools_changed=True)
    )
    # SDK 1.12.4 defaults subscribe=False even when low-level handlers exist.
    options.capabilities.resources.subscribe = True
    async with stdio_server() as (read, write):
        await app.run(read, write, options)


if __name__ == "__main__":
    anyio.run(main)
