"""Supervisor Agent — LangGraph StateGraph orchestrating four specialist agents.

Fans out to Security, Quality, Test-Gap, and Documentation agents in parallel via
LangGraph's Send API. Each agent node catches its own exceptions (partial-failure
tolerance). After all agents complete, the aggregate node merges results.

Every node also reports a structured :class:`AgentOutcome` into ``agent_outcomes``.
That is the single source of truth for whether an agent actually ran; downstream
consumers must not infer it from note wording, which is written for humans and will
drift.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
import subprocess
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langgraph.graph import StateGraph
    from langgraph.types import Send

from backend.agents.state import AgentOutcome, ReviewState

logger = logging.getLogger(__name__)

AGENT_NAMES = ("security", "quality", "test_gap", "documentation")


def _run_security_node(state: ReviewState) -> dict[str, Any]:
    """Run the Security Agent; tolerates failure."""
    from backend.agents.security_agent import SecurityAgent

    workspace_path = state.get("workspace_path", "")
    diff = state.get("diff", "")
    agent_name = "security"
    try:
        agent = SecurityAgent()
        result = agent.run(workspace_path, diff)
        # The agent reports its own outcome (it knows whether triage succeeded).
        outcome = result.outcome
        # Every scanner failing also means no security signal at all, which must not
        # be reported as a clean run even though triage was never attempted.
        if result.failed_scanners and not result.succeeded_scanners:
            outcome = AgentOutcome.DEGRADED
        return {
            "raw_findings": {agent_name: result.raw_findings},
            "triaged_findings": {agent_name: result.triaged_findings},
            "scanner_statuses": {agent_name: result.scanner_statuses},
            "agent_notes": {agent_name: result.notes},
            "agent_outcomes": {agent_name: outcome.value},
        }
    except Exception as exc:
        logger.exception("Security agent failed: %s", exc)
        return {
            "raw_findings": {agent_name: []},
            "triaged_findings": {agent_name: []},
            "scanner_statuses": {agent_name: []},
            "agent_notes": {agent_name: [f"Agent failed: {exc}"]},
            "agent_outcomes": {agent_name: AgentOutcome.FAILED.value},
        }


def _run_quality_node(state: ReviewState, *, standards_reader=None) -> dict[str, Any]:
    """Run the Quality Agent; tolerates failure."""
    from backend.agents.quality_agent import QualityAgent

    diff = state.get("diff", "")
    pr = state.get("pr")
    changed_files = pr.changed_files if pr else []
    workspace_path = state.get("workspace_path", "")
    installation_id = state.get("installation_id")
    agent_name = "quality"
    try:
        options = {"standards_reader": standards_reader} if standards_reader is not None else {}
        agent = QualityAgent(installation_id=installation_id, standards_version=state.get("standards_version"), **options)
        # workspace_path enables the AST symbol-existence gates.
        result = agent.run(
            diff,
            changed_files,
            workspace_path,
            installation_id=installation_id,
        )
        serialized = asdict(result)
        serialized["outcome"] = result.outcome.value
        serialized["failure_reason"] = result.failure_reason
        return {
            "quality_result": {agent_name: serialized},
            "agent_notes": {agent_name: result.notes},
            "agent_outcomes": {agent_name: result.outcome.value},
        }
    except Exception as exc:
        logger.exception("Quality agent failed: %s", exc)
        return {
            "quality_result": {
                agent_name: {
                    "findings": [],
                    "notes": [],
                    "outcome": AgentOutcome.FAILED.value,
                    "failure_reason": str(exc),
                }
            },
            "agent_notes": {agent_name: [f"Agent failed: {exc}"]},
            "agent_outcomes": {agent_name: AgentOutcome.FAILED.value},
        }


def _run_test_gap_node(state: ReviewState) -> dict[str, Any]:
    """Run the Test-Gap Agent; tolerates failure."""
    from backend.agents.test_gap_agent import TestGapAgent

    diff = state.get("diff", "")
    pr = state.get("pr")
    changed_files = pr.changed_files if pr else []
    workspace_path = state.get("workspace_path", "")
    agent_name = "test_gap"
    try:
        agent = TestGapAgent()
        result = agent.run(diff, changed_files, workspace_path)
        serialized = {
            "gaps": [asdict(g) for g in result.gaps],
            "drafted_tests": [asdict(d) for d in result.drafted_tests],
            "notes": result.notes,
        }
        return {
            "test_gap_result": {agent_name: serialized},
            "agent_notes": {agent_name: result.notes},
            "agent_outcomes": {agent_name: result.outcome.value},
        }
    except Exception as exc:
        logger.exception("Test-gap agent failed: %s", exc)
        return {
            "test_gap_result": {agent_name: {"gaps": [], "drafted_tests": [], "notes": []}},
            "agent_notes": {agent_name: [f"Agent failed: {exc}"]},
            "agent_outcomes": {agent_name: AgentOutcome.FAILED.value},
        }


def _run_documentation_node(state: ReviewState) -> dict[str, Any]:
    """Run the Documentation Agent; tolerates failure."""
    from backend.agents.documentation_agent import DocumentationAgent

    diff = state.get("diff", "")
    pr = state.get("pr")
    changed_files = pr.changed_files if pr else []
    workspace_path = state.get("workspace_path", "")
    agent_name = "documentation"
    try:
        agent = DocumentationAgent()
        result = agent.run(diff, changed_files, workspace_path)
        serialized = {
            "flagged_functions": [asdict(f) for f in result.flagged_functions],
            "drafted_docstrings": [asdict(d) for d in result.drafted_docstrings],
            "notes": result.notes,
        }
        return {
            "doc_result": {agent_name: serialized},
            "agent_notes": {agent_name: result.notes},
            "agent_outcomes": {agent_name: result.outcome.value},
        }
    except Exception as exc:
        logger.exception("Documentation agent failed: %s", exc)
        return {
            "doc_result": {agent_name: {"flagged_functions": [], "drafted_docstrings": [], "notes": []}},
            "agent_notes": {agent_name: [f"Agent failed: {exc}"]},
            "agent_outcomes": {agent_name: AgentOutcome.FAILED.value},
        }


def _fan_out(state: ReviewState) -> list[Send]:
    """Conditional edge that dispatches all four agents in parallel."""
    from langgraph.types import Send

    return [
        Send("security", state),
        Send("quality", state),
        Send("test_gap", state),
        Send("documentation", state),
    ]


def _aggregate(state: ReviewState) -> dict[str, Any]:
    """Fan-in convergence point.

    All per-agent state is already merged via the Annotated reducers by the time
    this node executes. This node logs status and passes through.
    """
    outcomes = state.get("agent_outcomes", {})
    by_outcome: dict[AgentOutcome, list[str]] = {}
    for name in AGENT_NAMES:
        outcome = AgentOutcome.coerce(outcomes.get(name, AgentOutcome.UNKNOWN.value))
        by_outcome.setdefault(outcome, []).append(name)

    logger.info(
        "Aggregation complete: %d/%d agents OK (degraded: %s, failed: %s, unknown: %s)",
        len(by_outcome.get(AgentOutcome.OK, [])),
        len(AGENT_NAMES),
        by_outcome.get(AgentOutcome.DEGRADED) or "none",
        by_outcome.get(AgentOutcome.FAILED) or "none",
        by_outcome.get(AgentOutcome.UNKNOWN) or "none",
    )
    return {}


def build_supervisor_graph(
    progress=None, *, analysis_deadline=None, checkpoints=None, provider_request_limit=None, standards_reader=None,
) -> StateGraph:
    """Construct and compile the supervisor StateGraph."""
    from langgraph.graph import END, START, StateGraph
    from threading import Event, Lock
    from backend.tools.review_budget import ProviderRequestBudget, provider_request_budget

    graph = StateGraph(ReviewState)
    core_done = Event()
    core_lock = Lock()
    core_pending = {"security", "quality"}
    request_budget = None if provider_request_limit is None else ProviderRequestBudget(provider_request_limit)

    def tracked(name, node):
        def execute(state):
            from backend.tools.review_budget import required_analysis_done

            token = required_analysis_done.set(
                core_done if analysis_deadline is not None and name in {"test_gap", "documentation"} else None
            )
            request_token = provider_request_budget.set(request_budget)
            try:
                pr = state.get("pr")
                logger.info("review=%s phase=%s input files=%r diff_chars=%d",
                            state.get("review_id"), name, pr.changed_files if pr else [], len(state.get("diff") or ""))
                result = run(state)
                coverage = result.get("agent_coverage", {}).get(name, {})
                logger.info("review=%s phase=%s output outcome=%s findings=%s analyzed=%r excluded=%r batches=%s scanners=%r",
                            state.get("review_id"), name, result["agent_outcomes"][name], coverage.get("findings"),
                            coverage.get("analyzed_files"), coverage.get("excluded_files"), coverage.get("batches"),
                            coverage.get("scanners"))
                return result
            except Exception as exc:
                logger.error("review=%s phase=%s error=%s", state.get("review_id"), name, type(exc).__name__)
                raise
            finally:
                provider_request_budget.reset(request_token)
                required_analysis_done.reset(token)
                if name in {"security", "quality"}:
                    with core_lock:
                        core_pending.discard(name)
                        if not core_pending:
                            core_done.set()

        def run(state):
            from backend.services.agent_checkpoints import quality_checkpoints
            from backend.tools.llm_metrics import agent_metrics
            from backend.tools.llm_client import source_installation
            from backend.tools.review_budget import deadline
            from backend.services.agent_coverage import classify, current
            if checkpoints:
                saved = checkpoints.load(name)
                if saved is not None:
                    if progress:
                        progress("agent", "reused", name)
                        progress("agent", saved["agent_outcomes"][name], name)
                    metadata = saved.get("agent_coverage", {}).get(name)
                    if metadata:
                        metadata["batches"]["reused"] += metadata["batches"]["completed"]
                        metadata["batches"]["completed"] = 0
                    return saved
            if progress:
                progress("agent", "started", name)
            pr = state.get("pr")
            with agent_metrics(name, repo=pr.repo_full_name if pr else None,
                               pr=pr.pr_number if pr else None, revision=pr.head_sha if pr else None, progress=progress):
                token = deadline.set(analysis_deadline)
                checkpoint_token = quality_checkpoints.set(
                    checkpoints if name == "quality" and hasattr(checkpoints, "quality_batch") else None
                )
                coverage = classify(pr.changed_files if pr else [], name)
                coverage_token = current.set(coverage)
                source_token = source_installation.set(state.get("installation_id"))
                try:
                    result = node(state)
                    if name == "quality":
                        quality = result.get("quality_result", {}).get(name, {})
                        if (quality.get("failure_reason") or "").startswith("Python Quality batches exclude") and not coverage.batches["failed"]:
                            result["agent_outcomes"][name] = "ok"
                            quality["outcome"] = "ok"
                            quality["failure_reason"] = None
                    from backend.agents.frontend_analysis import extend_result
                    try:
                        if standards_reader is None:
                            extend_result(name, state, result)
                        else:
                            extend_result(name, state, result, standards_reader=standards_reader)
                    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                        result["agent_outcomes"][name] = AgentOutcome.DEGRADED.value
                        coverage.batches["failed"] += 1
                        result["agent_notes"][name].append(f"Frontend analysis incomplete: {exc}")
                        if name == "quality":
                            result["quality_result"][name]["outcome"] = AgentOutcome.DEGRADED.value
                            result["quality_result"][name]["failure_reason"] = f"Frontend analysis incomplete: {exc}"
                    data_key = {"quality": ("quality_result", "findings"), "test_gap": ("test_gap_result", "gaps"),
                                "documentation": ("doc_result", "flagged_functions")}.get(name)
                    if data_key:
                        coverage.findings = len(result.get(data_key[0], {}).get(name, {}).get(data_key[1], []))
                    else:
                        coverage.findings = len({f.fingerprint for f in result.get("raw_findings", {}).get(name, [])})
                        statuses = result.get("scanner_statuses", {}).get(name, [])
                        for scanner in statuses:
                            supported = coverage.eligible_files
                            if scanner.scanner == "bandit":
                                supported = [p for p in supported if p.endswith(".py")]
                            elif scanner.scanner == "semgrep":
                                from pathlib import PurePosixPath
                                supported = [p for p in supported if PurePosixPath(p).suffix.lower() in
                                             {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"} and not p.endswith(".d.ts")]
                            coverage.scanners.append({"scanner": scanner.scanner, "completed": scanner.ok,
                                                      "eligible_files": supported})
                            if scanner.ok:
                                coverage.analyzed(supported)
                    scope_gaps = set(state.get("scope_exclusions", [])) & set(coverage.eligible_files)
                    if name == "security" and "scope_exclusions" in state:
                        from backend.agents._diff_utils import parse_diff_hunks

                        added = parse_diff_hunks(state.get("diff", ""), include_deletions=False)
                        scope_gaps.update(path for path in coverage.eligible_files if not added.get(path))
                    if scope_gaps:
                        coverage.analyzed_files = [path for path in coverage.analyzed_files if path not in scope_gaps]
                        coverage.excluded_files.extend(
                            {"path": path, "reason": "No analyzable lines in the recorded PR diff"}
                            for path in sorted(scope_gaps)
                        )
                    coverage.finish(result["agent_outcomes"][name])
                    result["agent_coverage"] = {name: asdict(coverage)}
                finally:
                    current.reset(coverage_token)
                    source_installation.reset(source_token)
                    quality_checkpoints.reset(checkpoint_token)
                    deadline.reset(token)
            if checkpoints and result["agent_outcomes"][name] == AgentOutcome.OK.value:
                checkpoints.save(name, result)
            if progress:
                progress("agent", result["agent_outcomes"][name], name)
            return result
        return execute
    graph.add_node("security", tracked("security", _run_security_node))
    from functools import partial
    quality_node = _run_quality_node if standards_reader is None else partial(
        _run_quality_node, standards_reader=standards_reader,
    )
    graph.add_node("quality", tracked("quality", quality_node))
    graph.add_node("test_gap", tracked("test_gap", _run_test_gap_node))
    graph.add_node("documentation", tracked("documentation", _run_documentation_node))
    graph.add_node("aggregate", _aggregate)

    def dispatch(state):
        with core_lock:
            core_pending.update(("security", "quality"))
            core_done.clear()
        return _fan_out(state)

    graph.add_conditional_edges(START, dispatch)
    graph.add_edge("security", "aggregate")
    graph.add_edge("quality", "aggregate")
    graph.add_edge("test_gap", "aggregate")
    graph.add_edge("documentation", "aggregate")
    graph.add_edge("aggregate", END)

    return graph.compile()
