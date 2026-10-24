"""Host callbacks and a real subprocess transport; no HTTP, shell or model calls."""

import argparse
from contextlib import asynccontextmanager
from datetime import timedelta
import json
from pathlib import Path
import sys

import anyio
from mcp import ClientSession, McpError, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

from advanced.common import RESOURCE_URI
from advanced.policy import ConsentPolicy


class Notifications:
    def __init__(self):
        self.events = []

    async def receive(self, message):
        if isinstance(message, Exception):
            raise message
        if isinstance(message, types.ServerNotification):
            if len(self.events) >= 64:
                raise RuntimeError("notification budget exhausted")
            self.events.append(message.root.model_dump(mode="json", by_alias=True, exclude_none=True))

    def count(self, method):
        return sum(event["method"] == method for event in self.events)


@asynccontextmanager
async def connect(policy=None, notifications=None, callbacks=None):
    notices = notifications or Notifications()
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "advanced.server"],
        cwd=str(Path(__file__).resolve().parent.parent),
        env={"PYTHONPATH": str(Path(__file__).resolve().parent.parent)},
    )
    callback_options = {}
    if policy is not None:
        callback_options = {
            "sampling_callback": policy.sampling,
            "elicitation_callback": policy.elicitation,
            "list_roots_callback": policy.roots,
        }
    callback_options.update(callbacks or {})
    with anyio.fail_after(15):
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(
                read, write, read_timeout_seconds=timedelta(seconds=4),
                message_handler=notices.receive, **callback_options,
            ) as session:
                initialized = await session.initialize()
                yield session, initialized, notices


async def discover(session, kind, *, max_pages=4, max_items=16):
    if kind not in {"tools", "resources", "prompts"}:
        raise ValueError("unknown catalog")
    cursor = None
    seen_cursors, seen_items = set(), set()
    items = []
    for page_number in range(1, max_pages + 1):
        result = await getattr(session, f"list_{kind}")(cursor=cursor)
        batch = getattr(result, kind)
        if not batch:
            raise ValueError("empty discovery page")
        for item in batch:
            identity = str(item.uri) if kind == "resources" else item.name
            if identity in seen_items:
                raise ValueError("duplicate discovery identity")
            seen_items.add(identity)
            items.append(item.model_dump(mode="json", by_alias=True, exclude_none=True))
            if len(items) > max_items:
                raise ValueError("discovery item budget exhausted")
        cursor = result.nextCursor
        if cursor is None:
            return {"pages": page_number, "items": items}
        if not isinstance(cursor, str) or not cursor or len(cursor) > 128 or cursor in seen_cursors:
            raise ValueError("unsafe or repeated discovery cursor")
        seen_cursors.add(cursor)
    raise ValueError("discovery page budget exhausted")


def payload(result):
    if result.isError:
        raise RuntimeError(result.content[0].text)
    if not isinstance(result.structuredContent, dict):
        raise RuntimeError("expected structured synthetic output")
    return result.structuredContent


async def cancel_work(session):
    # Pinned SDK 1.12.4 has no public outgoing-ID accessor. No other request
    # may start between this capture and call_tool; never cancel initialize.
    request_id = session._request_id
    progress = []

    async def on_progress(value, total, message):
        progress.append(value)
        if len(progress) == 1:
            await session.send_notification(types.ClientNotification(types.CancelledNotification(
                method="notifications/cancelled",
                params=types.CancelledNotificationParams(requestId=request_id, reason="Synthetic learner cancellation"),
            )))

    try:
        await session.call_tool("work", {}, progress_callback=on_progress)
    except McpError as exc:
        if exc.error.code != 0 or exc.error.message != "Request cancelled":
            raise
    else:
        raise RuntimeError("work completed instead of acknowledging cancellation")
    for _ in range(20):
        state = payload(await session.call_tool("state", {}))
        if state["active"] == 0 and state["cancelled"] == 1:
            return {"progress": progress, "active": state["active"], "cancelled": state["cancelled"]}
        await anyio.sleep(0.01)
    raise RuntimeError("cancellation did not clean up work")


async def wait_notices(notices, method, count):
    with anyio.fail_after(2):
        while notices.count(method) < count:
            await anyio.sleep(0.01)


async def demo(consent=False):
    policy = ConsentPolicy(synthetic_consent=consent)
    async with connect(policy) as (session, initialized, notices):
        report = {
            "protocol": initialized.protocolVersion,
            "sdk": "1.12.4",
            "synthetic_consent": consent,
            "live_inference": False,
            "discovery": {kind: await discover(session, kind) for kind in ("tools", "resources", "prompts")},
        }
        for name in ("sample", "elicit", "roots"):
            result = await session.call_tool(name, {})
            if name != "roots" and result.isError == consent:
                raise RuntimeError(f"unexpected consent outcome for {name}")
            report[name] = {
                "isError": result.isError,
                "output": result.structuredContent if not result.isError else result.content[0].text,
            }
        report["cancellation"] = await cancel_work(session)
        await session.subscribe_resource(AnyUrl(RESOURCE_URI))
        before = await session.read_resource(AnyUrl(RESOURCE_URI))
        payload(await session.call_tool("publish", {}))
        await wait_notices(notices, "notifications/resources/updated", 1)
        after = await session.read_resource(AnyUrl(RESOURCE_URI))
        if before == after:
            raise RuntimeError("resource did not change")
        await session.unsubscribe_resource(AnyUrl(RESOURCE_URI))
        payload(await session.call_tool("publish", {}))
        await wait_notices(notices, "notifications/prompts/list_changed", 2)
        if notices.count("notifications/resources/updated") != 1:
            raise RuntimeError("resource notification after unsubscribe")
        report["resource_updates"] = notices.count("notifications/resources/updated")
        report["notifications"] = notices.events
        report["rediscovery"] = {kind: await discover(session, kind) for kind in ("tools", "resources", "prompts")}
        report["state"] = payload(await session.call_tool("state", {}))
        report["callback_events"] = policy.events
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic-consent", action="store_true", help="Explicitly approve fixed fake callbacks; never live inference")
    args = parser.parse_args()
    print(json.dumps(anyio.run(demo, args.synthetic_consent), indent=2))


if __name__ == "__main__":
    main()
