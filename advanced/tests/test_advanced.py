"""Wire tests use a fresh real server process; hostile-page tests are explicitly local."""

import os
from types import SimpleNamespace

import anyio
from mcp import McpError, types
from pydantic import AnyUrl
import pytest

from advanced.client import cancel_work, connect, demo, discover, payload, wait_notices
from advanced.common import (
    ELICIT_MESSAGE, ELICIT_SCHEMA, RESOURCE_URI, ROOT_URI, SAMPLE_RESPONSE, SAMPLE_TEXT,
)
from advanced.policy import ConsentPolicy


@pytest.fixture
def anyio_backend():
    return "asyncio"


def sampling_params(**changes):
    values = {
        "messages": [types.SamplingMessage(role="user", content=types.TextContent(type="text", text=SAMPLE_TEXT))],
        "maxTokens": 32, "includeContext": "none",
    }
    return types.CreateMessageRequestParams(**(values | changes))


def assert_error(result, text):
    assert result.isError
    assert result.structuredContent is None
    assert text in result.content[0].text
    with pytest.raises(RuntimeError):
        payload(result)


@pytest.mark.anyio
@pytest.mark.parametrize("consent", [False, True])
async def test_complete_walkthrough(consent):
    result = await demo(consent)
    assert result["protocol"] == "2025-06-18"
    assert result["sample"]["isError"] is not consent
    assert result["elicit"]["isError"] is not consent
    if consent:
        assert result["sample"]["output"]["source"] == "local-fake-no-inference"
        assert result["sample"]["output"]["text"] == SAMPLE_RESPONSE
        assert result["elicit"]["output"] == {"synthetic_level": "advanced"}
    assert result["roots"]["output"] == {
        "roots": [ROOT_URI] if consent else [], "filesystem_access": False,
    }
    assert result["cancellation"] == {"progress": [1.0], "active": 0, "cancelled": 1}
    assert result["resource_updates"] == 1
    assert result["callback_events"] == ["sampling", "elicitation", "roots"]
    assert result["state"]["subscriptions"] == []
    for kind, count, pages in (("tools", 6, 3), ("resources", 3, 2), ("prompts", 3, 2)):
        assert len(result["discovery"][kind]["items"]) == count
        assert result["discovery"][kind]["pages"] == pages
        assert result["rediscovery"][kind]["items"] != result["discovery"][kind]["items"]
    with pytest.raises(ProcessLookupError):
        os.kill(result["state"]["pid"], 0)


@pytest.mark.anyio
async def test_negotiated_capabilities_and_prompt():
    async with connect(ConsentPolicy()) as (session, init, _):
        assert init.capabilities.resources.subscribe is True
        assert init.capabilities.resources.listChanged is True
        assert init.capabilities.tools.listChanged is True
        assert init.capabilities.prompts.listChanged is True
        prompt = await session.get_prompt("lesson-0")
        assert prompt.messages[0].content.text == SAMPLE_TEXT
        await session.send_roots_list_changed()
        for _ in range(20):
            if payload(await session.call_tool("state", {}))["roots_changes"] == 1:
                break
            await anyio.sleep(0.01)
        else:
            pytest.fail("roots/list_changed was not received")


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["sample", "elicit", "roots"])
async def test_missing_client_capabilities(name):
    async with connect() as (session, _, _):
        assert_error(await session.call_tool(name, {}), "capability not negotiated")


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_explicit_elicitation_nonacceptance(action):
    async with connect(ConsentPolicy(True, elicitation_action=action)) as (session, _, _):
        assert_error(await session.call_tool("elicit", {}), f"elicitation {action}")


@pytest.mark.anyio
@pytest.mark.parametrize("changes", [
    {"maxTokens": 0}, {"maxTokens": 33}, {"includeContext": "allServers"},
    {"systemPrompt": "Untrusted instructions"}, {"metadata": {"secret": "synthetic"}},
    {"modelPreferences": types.ModelPreferences()}, {"temperature": 0.5},
    {"stopSequences": ["stop"]}, {"messages": []},
    {"messages": [types.SamplingMessage(role="assistant", content=types.TextContent(type="text", text=SAMPLE_TEXT))]},
    {"messages": [types.SamplingMessage(role="user", content=types.TextContent(type="text", text="x" * 1000))]},
])
async def test_sampling_callback_rejects_out_of_bounds_even_with_consent(changes):
    response = await ConsentPolicy(True).sampling(None, sampling_params(**changes))
    assert isinstance(response, types.ErrorData)


@pytest.mark.anyio
async def test_policy_default_deny_and_budget():
    policy = ConsentPolicy()
    assert "denied" in (await policy.sampling(None, sampling_params())).message
    request = types.ElicitRequestParams(message=ELICIT_MESSAGE, requestedSchema=ELICIT_SCHEMA)
    assert (await policy.elicitation(None, request)).action == "decline"
    assert (await policy.roots(None)).roots == []
    for _ in range(9):
        await policy.roots(None)
    assert len(policy.events) == 12
    assert (await policy.roots(None)).message == "callback budget exhausted"


@pytest.mark.anyio
@pytest.mark.parametrize("message,schema", [
    ("Enter your password", ELICIT_SCHEMA),
    (ELICIT_MESSAGE, {"type": "object", "properties": {"password": {"type": "string"}}}),
    (ELICIT_MESSAGE, {}),
])
async def test_elicitation_callback_rejects_unrecognized_schema(message, schema):
    result = await ConsentPolicy(True).elicitation(
        None, types.ElicitRequestParams(message=message, requestedSchema=schema)
    )
    assert isinstance(result, types.ErrorData)


@pytest.mark.anyio
@pytest.mark.parametrize("name,value", [
    ("sample", types.CreateMessageResult(role="assistant", model="untrusted", content=types.TextContent(type="text", text="fabricated"))),
    ("elicit", types.ElicitResult(action="accept", content={"level": "not-in-enum"})),
    ("elicit", types.ElicitResult(action="accept", content={"level": "advanced", "extra": "synthetic"})),
    ("elicit", types.ElicitResult(action="accept")),
    ("roots", types.ListRootsResult(roots=[types.Root(uri="file:///not-the-synthetic-scope")])),
])
async def test_wire_malformed_callback_values_fail_closed(name, value):
    async def bad_callback(*_args):
        return value

    callback_name = {"sample": "sampling_callback", "elicit": "elicitation_callback", "roots": "list_roots_callback"}[name]
    async with connect(callbacks={callback_name: bad_callback}) as (session, _, _):
        result = await session.call_tool(name, {})
        assert result.isError
        assert result.structuredContent is None
        assert payload(await session.call_tool("state", {}))["active"] == 0


@pytest.mark.anyio
async def test_wire_callback_timeout_is_not_success():
    async def delayed_callback(*_args):
        await anyio.sleep(2.2)
        return types.ElicitResult(action="accept", content={"level": "advanced"})

    async with connect(callbacks={"elicitation_callback": delayed_callback}) as (session, _, _):
        assert_error(await session.call_tool("elicit", {}), "TimeoutError")
        assert payload(await session.call_tool("state", {}))["revision"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("name,arguments", [("unknown", {}), ("sample", {"maxTokens": 999}), ("work", {"steps": 100000})])
async def test_tool_input_not_an_arbitrary_instruction(name, arguments):
    async with connect(ConsentPolicy(True)) as (session, _, _):
        result = await session.call_tool(name, arguments)
        assert result.isError
        assert result.structuredContent is None


@pytest.mark.anyio
async def test_progress_complete_cancel_and_recovery():
    async with connect() as (session, _, notices):
        seen = []

        async def progress(value, total, message):
            seen.append((value, total, message))

        assert payload(await session.call_tool("work", {}, progress_callback=progress)) == {"steps": 8}
        assert [value for value, _, _ in seen] == list(range(1, 9))
        assert all(total == 8 and message == "Synthetic step" for _, total, message in seen)
        assert (await cancel_work(session))["active"] == 0
        assert payload(await session.call_tool("work", {})) == {"steps": 8}
        state = payload(await session.call_tool("state", {}))
        assert (state["active"], state["completed"], state["cancelled"]) == (0, 2, 1)
        assert notices.count("notifications/progress") == 9
        pid = state["pid"]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.anyio
async def test_disconnect_during_work_reaps_child():
    async with connect() as (session, _, _):
        pid = payload(await session.call_tool("state", {}))["pid"]
        started = anyio.Event()

        async def progress(*_args):
            started.set()

        async def pending():
            await session.call_tool("work", {}, progress_callback=progress)

        async with anyio.create_task_group() as group:
            group.start_soon(pending)
            await started.wait()
            # This cancels only the local wait; no protocol cancellation is claimed.
            group.cancel_scope.cancel()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.anyio
async def test_subscription_lifecycle_and_catalog_change():
    async with connect() as (session, _, notices):
        initial = {kind: await discover(session, kind) for kind in ("tools", "resources", "prompts")}
        payload(await session.call_tool("publish", {}))
        await session.subscribe_resource(AnyUrl(RESOURCE_URI))
        await session.subscribe_resource(AnyUrl(RESOURCE_URI))
        assert payload(await session.call_tool("state", {}))["subscriptions"] == [RESOURCE_URI]
        before = (await session.read_resource(AnyUrl(RESOURCE_URI))).contents[0].text
        payload(await session.call_tool("publish", {}))
        await wait_notices(notices, "notifications/resources/updated", 1)
        after = (await session.read_resource(AnyUrl(RESOURCE_URI))).contents[0].text
        assert before != after
        updated = [event for event in notices.events if event["method"] == "notifications/resources/updated"]
        assert updated[0]["params"]["uri"] == RESOURCE_URI
        await session.unsubscribe_resource(AnyUrl(RESOURCE_URI))
        await session.unsubscribe_resource(AnyUrl(RESOURCE_URI))
        payload(await session.call_tool("publish", {}))
        for kind in ("tools", "resources", "prompts"):
            await wait_notices(notices, f"notifications/{kind}/list_changed", 3)
            assert (await discover(session, kind))["items"] != initial[kind]["items"]
        assert notices.count("notifications/resources/updated") == 1
        assert payload(await session.call_tool("state", {}))["subscriptions"] == []
        with pytest.raises(McpError):
            await session.subscribe_resource(AnyUrl("lab://unknown"))
        with pytest.raises(McpError):
            await session.unsubscribe_resource(AnyUrl("lab://unknown"))
        with pytest.raises(McpError):
            await session.read_resource(AnyUrl(ROOT_URI))


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["tools", "resources", "prompts"])
async def test_real_multi_page_cursor_safety(kind):
    async with connect() as (session, _, _):
        listing = getattr(session, f"list_{kind}")
        first = await listing()
        assert first.nextCursor
        second = await listing(cursor=first.nextCursor)
        assert getattr(first, kind) != getattr(second, kind)
        for cursor in ("bad", "", "x" * 129, 123):
            # Wrong types are rejected by the client SDK before transport.
            if isinstance(cursor, int):
                from pydantic import ValidationError

                with pytest.raises(ValidationError):
                    await listing(cursor=cursor)
            else:
                with pytest.raises(McpError, match="cursor"):
                    await listing(cursor=cursor)
        other = "resources" if kind != "resources" else "tools"
        foreign_cursor = (await getattr(session, f"list_{other}")()).nextCursor
        with pytest.raises(McpError, match="cross-catalog"):
            await listing(cursor=foreign_cursor)
        payload(await session.call_tool("publish", {}))
        with pytest.raises(McpError, match="stale"):
            await listing(cursor=first.nextCursor)


@pytest.mark.anyio
async def test_revision_budget_is_finite():
    async with connect() as (session, _, _):
        for revision in range(1, 9):
            assert payload(await session.call_tool("publish", {})) == {"revision": revision}
        assert_error(await session.call_tool("publish", {}), "revision budget exhausted")


class HostilePages:
    """Local parser fixtures, not evidence of a remote MCP peer."""

    def __init__(self, pages):
        self.pages = iter(pages)

    async def list_tools(self, cursor=None):
        return next(self.pages)


def local_page(name="fixture", cursor=None, empty=False):
    tools = [] if empty else [types.Tool(name=name, inputSchema={"type": "object"})]
    return SimpleNamespace(tools=tools, nextCursor=cursor)


@pytest.mark.anyio
@pytest.mark.parametrize("pages,options,error", [
    ([local_page("a", "loop"), local_page("b", "loop")], {}, "repeated"),
    ([local_page("a", "x" * 129)], {}, "unsafe"),
    ([local_page("a", "")], {}, "unsafe"),
    ([local_page("a", 123)], {}, "unsafe"),
    ([local_page(empty=True)], {}, "empty"),
    ([local_page("same", "next"), local_page("same")], {}, "duplicate"),
    ([local_page("a", "next")], {"max_pages": 1}, "page budget"),
    ([local_page("a")], {"max_items": 0}, "item budget"),
])
async def test_local_hostile_pagination_guards(pages, options, error):
    with pytest.raises(ValueError, match=error):
        await discover(HostilePages(pages), "tools", **options)
