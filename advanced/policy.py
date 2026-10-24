"""Host-owned consent decisions, independent of server capabilities."""

from dataclasses import dataclass, field

from mcp import types

from advanced.common import (
    ELICIT_MESSAGE,
    ELICIT_SCHEMA,
    ROOT_URI,
    SAMPLE_RESPONSE,
    SAMPLE_TEXT,
)


def refusal(message: str) -> types.ErrorData:
    return types.ErrorData(code=-32001, message=message)


@dataclass
class ConsentPolicy:
    synthetic_consent: bool = False
    elicitation_action: str = "accept"
    events: list[str] = field(default_factory=list)
    max_callbacks: int = 12

    def record(self, event: str) -> bool:
        if len(self.events) >= self.max_callbacks:
            return False
        self.events.append(event)
        return True

    async def sampling(self, _context, params):
        if not self.record("sampling"):
            return refusal("callback budget exhausted")
        if (
            params.maxTokens < 1
            or params.maxTokens > 32
            or params.includeContext != "none"
            or params.systemPrompt is not None
            or params.modelPreferences is not None
            or params.temperature is not None
            or params.stopSequences is not None
            or params.metadata is not None
            or len(params.messages) != 1
        ):
            return refusal("sampling request outside synthetic bounds")
        message = params.messages[0]
        if (
            message.role != "user"
            or not isinstance(message.content, types.TextContent)
            or message.content.text != SAMPLE_TEXT
        ):
            return refusal("unexpected sampling content")
        if not self.synthetic_consent:
            return refusal("sampling denied: explicit synthetic consent required")
        return types.CreateMessageResult(
            role="assistant",
            content=types.TextContent(type="text", text=SAMPLE_RESPONSE),
            model="local-fake-no-inference",
            stopReason="endTurn",
        )

    async def elicitation(self, _context, params):
        if not self.record("elicitation"):
            return refusal("callback budget exhausted")
        if params.message != ELICIT_MESSAGE or params.requestedSchema != ELICIT_SCHEMA:
            return refusal("elicitation request outside synthetic bounds")
        if not self.synthetic_consent:
            return types.ElicitResult(action="decline")
        if self.elicitation_action not in {"accept", "decline", "cancel"}:
            return refusal("invalid local consent action")
        if self.elicitation_action != "accept":
            return types.ElicitResult(action=self.elicitation_action)
        return types.ElicitResult(action="accept", content={"level": "advanced"})

    async def roots(self, _context):
        if not self.record("roots"):
            return refusal("callback budget exhausted")
        # A URI is scope metadata, never an instruction to open a path.
        roots = [types.Root(uri=ROOT_URI, name="Synthetic scope; NOT a grant")] if self.synthetic_consent else []
        return types.ListRootsResult(roots=roots)
