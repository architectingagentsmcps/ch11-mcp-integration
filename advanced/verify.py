"""Regenerate observations by running fixed local commands, never a shell."""

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import inspect
import json
from pathlib import Path
import platform
import subprocess
import sys
import xml.etree.ElementTree as ET

from mcp import ClientSession
from mcp.server.lowlevel import Server
from mcp.server.session import ServerSession

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "advanced" / "evidence"


def run(arguments, observations, interpreter=None):
    command = [interpreter or sys.executable, *arguments]
    completed = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=90, check=False
    )
    observation = {
        "argv": command, "cwd": ".", "exit_code": completed.returncode,
        "stdout": completed.stdout, "stderr": completed.stderr,
    }
    observations.append(observation)
    if completed.returncode:
        raise RuntimeError(f"Command failed: {arguments!r}\n{completed.stdout}\n{completed.stderr}")
    return completed.stdout


def test_counts(path):
    suites = ET.parse(path).getroot().findall("testsuite")
    counts = {key: sum(int(suite.get(key, 0)) for suite in suites)
              for key in ("tests", "failures", "errors", "skipped")}
    return {
        "total": counts["tests"],
        "passed": counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"],
        "failed": counts["failures"] + counts["errors"], "skipped": counts["skipped"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-python", help="Optional separate base MCP 1.9.0 interpreter for regression tests")
    args = parser.parse_args()
    EVIDENCE.mkdir(exist_ok=True)
    destination = EVIDENCE / "verification.json"
    # Remove a previous pass before executing so a failed rerun cannot retain it.
    destination.unlink(missing_ok=True)
    (EVIDENCE / "base-pytest.xml").unlink(missing_ok=True)
    observations = []
    result = {
        "status": "running", "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        "python": sys.version, "executable": sys.executable, "platform": platform.platform(),
        "sdk": {"distribution": "mcp", "version": version("mcp")},
        "commands": observations,
    }
    try:
        if version("mcp") != "1.12.4":
            raise RuntimeError("Use the isolated mcp==1.12.4 environment")
        run(["-m", "pip", "check"], observations)
        installed = run(["-m", "pip", "freeze"], observations)
        if set(installed.splitlines()) != set((ROOT / "advanced/requirements.lock").read_text().splitlines()):
            raise RuntimeError("installed distributions differ from advanced/requirements.lock")
        scenarios = {}
        for label, arguments in (
            ("default-deny", ["-m", "advanced.client"]),
            ("synthetic-approval", ["-m", "advanced.client", "--synthetic-consent"]),
        ):
            report = json.loads(run(arguments, observations))
            consent = label == "synthetic-approval"
            if (
                report["synthetic_consent"] != consent
                or report["live_inference"] is not False
                or report["sample"]["isError"] != (not consent)
                or report["elicit"]["isError"] != (not consent)
                or report["resource_updates"] != 1
                or report["cancellation"]["active"] != 0
                or report["cancellation"]["cancelled"] != 1
                or report["state"]["subscriptions"] != []
            ):
                raise RuntimeError(f"unexpected scenario observations: {label}")
            if report["protocol"] != "2025-06-18":
                raise RuntimeError("unexpected negotiated protocol")
            for kind, pages in (("tools", 3), ("resources", 2), ("prompts", 2)):
                if report["discovery"][kind]["pages"] != pages:
                    raise RuntimeError(f"unexpected discovery page count: {kind}")
            (EVIDENCE / f"{label}.json").write_text(json.dumps(report, indent=2) + "\n")
            scenarios[label] = {
                "protocol": report["protocol"], "synthetic_consent": consent,
                "sample_is_error": report["sample"]["isError"],
                "elicit_is_error": report["elicit"]["isError"],
                "roots": report["roots"]["output"],
                "discovery_pages": {kind: report["discovery"][kind]["pages"] for kind in ("tools", "resources", "prompts")},
                "cancelled": report["cancellation"]["cancelled"],
                "resource_updates": report["resource_updates"],
                "live_inference": report["live_inference"],
            }
        result["scenarios"] = scenarios
        result["protocol"] = "2025-06-18"
        run([
            "-m", "pytest", "-q", "-p", "no:cacheprovider", "advanced/tests",
            "--junitxml=advanced/evidence/pytest.xml",
        ], observations)
        result["tests"] = test_counts(EVIDENCE / "pytest.xml")
        if result["tests"]["total"] == 0 or result["tests"]["failed"] or result["tests"]["skipped"]:
            raise RuntimeError("non-passing or incomplete test run")
        if args.base_python:
            base_sdk = run(
                ["-c", "from importlib.metadata import version; print(version('mcp'))"],
                observations, args.base_python,
            ).strip()
            if base_sdk != "1.9.0":
                raise RuntimeError("base regression requires the unchanged MCP 1.9.0 environment")
            run([
                "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "tests",
                "--junitxml=advanced/evidence/base-pytest.xml",
            ], observations, args.base_python)
            base_counts = test_counts(EVIDENCE / "base-pytest.xml")
            skip_reasons = [
                {"test": case.get("name"), "reason": skipped.get("message")}
                for case in ET.parse(EVIDENCE / "base-pytest.xml").iter("testcase")
                if (skipped := case.find("skipped")) is not None
            ]
            result["base_regression"] = {
                "sdk": base_sdk, "tests": base_counts, "skip_reasons": skip_reasons,
                "note": "Pre-existing chapter-not-applicable skips are separate from the zero-skip advanced suite",
            }
            if not base_counts["passed"] or base_counts["failed"]:
                raise RuntimeError("base regression failed")
        signatures = {}
        for cls, names in (
            (ClientSession, ("__init__", "call_tool", "list_tools", "list_resources", "list_prompts", "subscribe_resource", "unsubscribe_resource")),
            (ServerSession, ("create_message", "elicit", "list_roots", "send_progress_notification", "send_resource_updated")),
            (Server, ("subscribe_resource", "unsubscribe_resource")),
        ):
            for name in names:
                signatures[f"{cls.__name__}.{name}"] = str(inspect.signature(getattr(cls, name)))
        result["sdk"]["installed_signatures"] = signatures
        source_paths = [ROOT / "README.md", ROOT / "requirements.txt", ROOT / "requirements.lock", ROOT / "pytest.ini"]
        source_paths += [
            path for path in (ROOT / "advanced").rglob("*")
            if path.is_file() and "evidence" not in path.parts and "__pycache__" not in path.parts
            and path.suffix in {".py", ".md", ".txt", ".lock"}
        ]
        result["source_files"] = {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(source_paths)
        }
        result["evidence_files"] = {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(EVIDENCE.iterdir()) if path.name != "verification.json" and path.is_file()
        }
        result["limits"] = [
            "Local synthetic fake sampling; no live inference, network or filesystem grants",
            "Single stdio session; in-memory state; no production consent UI or authorization",
            "Cancellation ID adapter uses pinned SDK private _request_id without concurrent request starts",
            "Hostile pagination guard fixtures are local; cursor and scenario tests use real stdio",
            "Version lock and SHA256 drift binding are not dependency authenticity guarantees",
        ]
        result["status"] = "passed"
    except BaseException as exc:
        result["status"] = "failed"
        result["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        destination.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "tests": result["tests"], "evidence": str(destination.relative_to(ROOT))}))


if __name__ == "__main__":
    main()
