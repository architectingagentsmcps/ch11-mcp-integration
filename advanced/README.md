# Advanced MCP: consent, scope and a changing conversation

The chapter's main lab discovers resources across two servers. This optional,
standalone extension continues from that foundation: a server can also request
host-mediated sampling and structured input, describe roots, report progress,
receive cancellation and notify clients that their cached view has changed.
These are protocol messages, not permission to act.

You will run one real Python server subprocess over native MCP stdio.
The client and server exchange actual requests, responses and notifications;
the tests do not replace their transport with an in-memory simulation.
Sampling alone is deliberately a **local fake response, not model inference**.
No API key, model service, network connection, database, Docker service,
learner login or real filesystem grant is needed.

All commands below start in the `ch11-mcp-integration` repository root.
Source paths are written as inline code so this walkthrough can also be read
inside the chapter without repository-relative hyperlinks.

## 1. Keep the protocol experiment isolated

The base application remains pinned to MCP Python SDK **1.9.0**. Do not upgrade
its `requirements.txt`, `requirements.lock`, Docker image or running environment
to follow this extension. The extension pins **mcp==1.12.4**, which implements
elicitation as well as sampling and roots, and negotiates protocol
**2025-06-18** in the verified run.

Create a separate Python 3.12 environment, then install the complete extension
lock rather than mixing the two sets of dependencies:

```bash
python3.12 -m venv .venv/advanced
.venv/advanced/bin/python -m pip install -r advanced/requirements.lock
.venv/advanced/bin/python -m pip check
```

Use the same interpreter for every command that follows. A different private
environment location is equally valid; replace `.venv/advanced/bin/python`
consistently. Environment creation and dependency download are setup steps;
the exercises themselves run offline.

`advanced/requirements.txt` records direct dependencies;
`advanced/requirements.lock` pins the resolved transitive set. Pydantic is
explicitly pinned to **2.11.7**: the SDK imports an internal typing helper that
is absent from newer Pydantic versions. An unconstrained install was observed
to fail at import time; the fix is isolated here, not applied to the base app.
The lock is a version lock, not a hash-verified supply-chain guarantee or a
claim of portability to every OS/Python combination.

## 2. Observe capability negotiation without granting consent

Run the default-deny host:

```bash
.venv/advanced/bin/python -m advanced.client
```

The output is a JSON observation report, not a generated answer. It includes:

- The negotiated protocol and `live_inference: false`.
- Actual discovery of six tools over three pages, three resources over two
  pages, and three prompts over two pages.
- An error for `sample`, because the host did not approve sampling.
- An error for `elicit`, because the host explicitly declined the selection.
- An empty roots list and `filesystem_access: false`.
- Real cancellation, resource update and catalog-change observations.

Capabilities answer “can this peer speak this part of the protocol?” They do
not answer “may this server use it now?” Supplying callbacks advertises
sampling, elicitation and roots even when the policy will deny the request.
The missing-capability tests initialize a client with no callbacks; the server
checks negotiation before attempting the corresponding reverse request and
returns an error instead.

Expected denial is recorded as `isError: true`, never replaced with fake
success content. The demonstration exits successfully only when the observed
denial matches the chosen scenario. Unexpected errors, timeouts, malformed
results or contradictory outcomes fail the command with a nonzero exit.

## 3. Opt in only to the fixed synthetic decisions

Run a second, fresh conversation:

```bash
.venv/advanced/bin/python -m advanced.client --synthetic-consent
```

This flag explicitly approves only the tiny vocabulary in `advanced/common.py`.
It does not grant general permission to a server or to future requests.
In `advanced/policy.py`, the host inspects a sampling request before returning
the fixed string labeled `LOCAL FAKE`. It accepts one exact user text,
`includeContext="none"` and at most 32 requested output tokens. System prompts,
model preferences, extra metadata, unexpected messages and broader context
requests are refused. The callback makes no model call, and its token cap is
a request-policy bound, not evidence that an actual tokenizer or model ran.
The server also checks the returned model label and expected synthetic text.

For elicitation, the server requests a small object with one `level` property,
restricted to `beginner` or `advanced`. The host recognizes the exact message
and schema, then explicitly returns `accept` with `{"level": "advanced"}`.
The server validates that content against the schema before using it.
`decline` and `cancel` are non-acceptance outcomes: neither applies a selection.
Do not use elicitation to collect passwords or other sensitive information.
The tests exercise these actions and schema-invalid “accepted” responses.

Each host policy records at most 12 callbacks. Reverse requests have a
two-second server deadline; requests have a four-second client read timeout;
the entire managed conversation has a 15-second deadline. The callbacks
themselves contain no waiting, file access, network access or model execution.
The delayed test callback is an explicit negative fixture that proves the
server timeout is surfaced as an error, not a successful selection.

## 4. Read roots as scope metadata, not filesystem authority

In the consent-enabled run the host returns the single synthetic root
`file:///__mcp_synthetic_not_a_grant__/`. No such directory is created, inspected
or opened. The server accepts only this known synthetic URI and always reports
`filesystem_access: false`. The denied run withholds even this scope metadata.

A root can help describe the client's intended scope, but is neither an OS
sandbox nor authorization to read files. Real applications need independent
path validation, access policy and execution isolation. This extension has no
filesystem-reading tool and rejects attempts to read the root as an MCP
resource. Its resources instead live under the synthetic `lab://` scheme.
`notifications/roots/list_changed` is also exercised in a real conversation;
receiving it changes an observation counter, never filesystem permissions.

## 5. Cancel a request, not just the local wait

`work` performs exactly eight synthetic steps, with a short asynchronous wait
between them. When a client supplies a progress callback, the SDK places a
progress token in the request metadata. The server sends
`notifications/progress` carrying that token, a monotonic step and total 8.
Without a progress token it does not invent progress notifications.

The demonstration waits for the first progress event and sends an actual
`notifications/cancelled` with the original request ID. The SDK cancels the
server request scope and returns its pinned-version cancellation error
(`code=0`, message `Request cancelled`). A `finally` block releases the active
work slot. The client confirms `active=0` and `cancelled=1` by making another
request. Completion, cancellation and successful subsequent work are tested
separately.

One implementation detail is intentionally visible: SDK 1.12.4 has no public
outgoing-request-ID accessor. `advanced/client.py` narrowly captures its
private `_request_id` immediately before the call, with no intervening
concurrent requests. This is an SDK-version-bound teaching adapter, not a
general concurrent cancellation API. Review it before changing SDK versions.

A local task cancellation or request timeout alone is **not** evidence that
the server stopped work. The disconnect test makes this distinction explicit:
it cancels a local waiter, closes stdio, then checks that the child process has
been reaped. Normal completion and protocol-cancellation tests also verify
subprocess cleanup. Cancellation is cooperative; it cannot undo external
effects. This lab has none.

## 6. Subscribe, invalidate, reread and unsubscribe

The server uses low-level SDK request hooks for
`resources/subscribe` and `resources/unsubscribe`. It advertises subscription
support explicitly: SDK 1.12.4 otherwise reports `subscribe=False` even when
these handlers are registered.

The demonstration subscribes to `lab://lessons/0`, reads it, calls the
synthetic `publish` tool, waits for `notifications/resources/updated`, and
rereads the resource. The resource body changes from one revision to another.
An update notification is an invalidation hint; it is not the resource body.

`publish` also changes catalog descriptions and emits
`notifications/resources/list_changed`, `notifications/tools/list_changed`
and `notifications/prompts/list_changed`. The client performs fresh discovery
afterward. A catalog-change notification does not itself contain a new catalog.

After unsubscribe, a second publish still emits catalog-change notifications,
but no resource-update notification. The demonstration checks that the total
resource-update count stays exactly one. Tests also cover publication before
subscription, duplicate subscribe/unsubscribe, unknown resource URIs and the
eight-revision publication budget. The set of subscribers and all revisions
exist only in that subprocess; closing it loses the state.

## 7. Follow real pages without trusting arbitrary cursors

The low-level list handlers return real `nextCursor` values. Do not stop after
the first response: it contains only two items. Follow the returned cursor
until `nextCursor` is absent. This lab implements all three catalogs, not just
tool discovery.

Cursors are bounded opaque strings identifying catalog, revision and offset.
The client passes them back unchanged. The server accepts only exact cursor
values valid for the current catalog and revision; malformed, oversized,
cross-catalog and stale values produce protocol errors. Cursors are not
credentials and are not signed authorization tokens.

The client independently limits discovery to four pages and sixteen items,
rejecting duplicate identities, empty pages, repeated cursors and invalid
cursor shapes. If the catalog changes midway, the stale cursor fails visibly;
there is no silent restart or merged partial success. A production host could
choose a separately bounded retry policy.

Wire tests exercise actual multi-page discovery and rejected server cursors.
Additional hostile-page tests use explicitly local fixtures to test client
loop/item/page guards. Those fixtures are not represented as remote protocol
traffic in the evidence.

## 8. Verify and inspect the observations

Run the protocol and boundary tests:

```bash
.venv/advanced/bin/python -m pytest -q -p no:cacheprovider advanced/tests
```

The checked run has **47 passed, 0 failed, 0 skipped**. It covers default denial,
synthetic approval, missing capabilities, bounded callback requests, malformed
responses, callback timeout, roots, progress, protocol cancellation, process
cleanup, subscriptions, change notifications, pagination and cursor safety.

To rerun both actual CLI cases and the tests, and regenerate source-bound JSON
evidence:

```bash
.venv/advanced/bin/python -m advanced.verify
```

`advanced/evidence/verification.json` records the actual interpreter, installed
SDK revision, negotiated protocol, commands, exit codes, test counts and a
`source_files` SHA256 mapping of code, tests, manifests and walkthroughs.
`advanced/evidence/default-deny.json` and
`advanced/evidence/synthetic-approval.json` retain the actual CLI reports.
`advanced/evidence/pytest.xml` retains the test runner's structured results.
The verifier fails on command errors, failed/skipped tests or unexpected
scenario observations; it does not manufacture a passing report after failure.
Source checksums detect drift, not authorship or authenticity.

Before releasing a changed extension, regenerate the evidence after the last
source edit. Use the isolated base application environment to run `tests/`
separately; never use the advanced dependency set as evidence that the
unchanged FastAPI application still works.

If that separate MCP 1.9.0 environment is already available, record both
validations in the same report without installing anything into it:

```bash
.venv/advanced/bin/python -m advanced.verify --base-python /absolute/path/to/base/bin/python
```

The checked base run has 44 passed and four pre-existing chapter-not-applicable
skips (`Registry chapter` and `Context chapter`), recorded separately from the
advanced suite's zero skips. The advanced async tests use AnyIO's pytest
plugin, included by the locked `anyio` dependency, with an explicit asyncio
backend; they do not depend on an absent `pytest-asyncio` plugin.

## Check your understanding

1. Why can a host advertise sampling capability but still deny every request?
2. What additional controls would be needed before a `file://` root could be
   used safely by a real filesystem-reading tool?
3. Which observed message proves protocol cancellation, and which subsequent
   observation shows cleanup?
4. Why should a client reread a resource after an update notification?
5. What would go wrong if discovery silently accepted a cursor from a previous
   catalog revision?

The important boundary is not “the server asked, so the host did it.” It is
“the protocol carried a request, the host applied a bounded policy, and both
sides exposed the actual outcome.” This exercise demonstrates that boundary
locally, not a production authorization system, user-consent UI, security
sandbox, multi-tenant subscription service or live inference integration.
