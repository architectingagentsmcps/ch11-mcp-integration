"""The complete synthetic input vocabulary of this lab."""

ROOT_URI = "file:///__mcp_synthetic_not_a_grant__/"
RESOURCE_URI = "lab://lessons/0"
SAMPLE_TEXT = "Explain the synthetic lesson in one sentence."
SAMPLE_RESPONSE = "LOCAL FAKE: this synthetic lesson demonstrates bounded MCP callbacks."
ELICIT_MESSAGE = "Choose a synthetic lesson level (no personal information)."
ELICIT_SCHEMA = {
    "type": "object",
    "properties": {"level": {"type": "string", "enum": ["beginner", "advanced"]}},
    "required": ["level"],
    "additionalProperties": False,
}
EMPTY_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
