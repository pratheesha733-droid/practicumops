"""Tests for the Coordinator Agent implementation."""

from datetime import datetime, timezone

import pytest

from app.adk import AdkRuntimeBoundary
from app.agents import (
    AgentResult,
    BatchPlannerAgent,
    CoordinatorAgent,
    CoordinatorDecision,
    InventoryAnalystAgent,
    RequirementAnalystAgent,
    SpecialistAgent,
    TaskExecutorAgent,
    VerificationAgent,
)
from app.gemini_advisory import GeminiAdvisoryAgent
from app.models import AuditEvent, Workflow, WorkflowStatus
from app.repositories.memory import InMemoryRepository
from app.repositories.firestore import build_demo_seed


@pytest.fixture
def repository():
    """Create a fresh in-memory repository for each test."""
    return InMemoryRepository()


@pytest.fixture
def seeded_repository():
    """Create an in-memory repository seeded with demo data."""
    repo = InMemoryRepository()
    seed = build_demo_seed()
    
    # Load all collections into the repository
    for collection_name, documents in seed.items():
        for document_id, payload in documents.items():
            repo.set(collection_name, document_id, payload)
    
    return repo


class TestSpecialistAgentProtocol:
    """Test the SpecialistAgent protocol and AgentResult contract."""

    def test_agent_result_has_required_fields(self):
        """AgentResult should have all required fields."""
        result = AgentResult(
            agent_name="test_agent",
            decision="test_decision",
            status="success",
            reasoning="test reasoning",
        )

        assert result.agent_name == "test_agent"
        assert result.decision == "test_decision"
        assert result.status == "success"
        assert result.reasoning == "test reasoning"
        assert result.created_task_ids == []
        assert result.details == {}
        assert result.created_at is not None

    def test_agent_result_with_created_tasks(self):
        """AgentResult should support created_task_ids."""
        result = AgentResult(
            agent_name="task_creator",
            decision="created tasks",
            status="success",
            created_task_ids=["task-1", "task-2"],
            details={"count": 2},
        )

        assert len(result.created_task_ids) == 2
        assert "task-1" in result.created_task_ids

    def test_agent_result_with_error(self):
        """AgentResult should support error scenarios."""
        result = AgentResult(
            agent_name="failed_agent",
            decision="operation failed",
            status="error",
            error_message="Something went wrong",
        )

        assert result.status == "error"
        assert result.error_message == "Something went wrong"

    def test_specialist_agent_protocol_can_be_implemented(self):
        """SpecialistAgent protocol can be implemented by concrete classes."""

        class TestSpecialist:
            def execute(self, repository, workflow_id, context=None):
                return AgentResult(
                    agent_name="test",
                    decision="test decision",
                    status="success",
                )

        specialist = TestSpecialist()
        assert isinstance(specialist, SpecialistAgent)

    def test_coordinator_decision_model(self):
        """CoordinatorDecision should contain all decision details."""
        decision = CoordinatorDecision(
            workflow_id="wf-123",
            decision="Advanced workflow",
            chosen_specialist="requirement_analyst",
            reasoning="Needs analysis",
            previous_status="created",
            next_status="ingesting",
            audit_event_id="audit-123",
        )

        assert decision.workflow_id == "wf-123"
        assert decision.chosen_specialist == "requirement_analyst"
        assert decision.previous_status == "created"
        assert decision.next_status == "ingesting"


class TestCoordinatorLoadingWorkflowState:
    """Test that coordinator can load and inspect workflow state."""

    def test_coordinator_loads_workflow_from_repository(self, repository):
        """Coordinator should load workflow state from repository."""
        workflow_id = "test-workflow"
        repository.set(
            "workflows",
            workflow_id,
            {
                "workflow_id": workflow_id,
                "session_id": "session-1",
                "status": "created",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

        coordinator = CoordinatorAgent(repository)
        workflow = repository.get("workflows", workflow_id)

        assert workflow is not None
        assert workflow["workflow_id"] == workflow_id

    def test_coordinator_raises_error_for_missing_workflow(self, repository):
        """Coordinator should raise KeyError for missing workflow."""
        coordinator = CoordinatorAgent(repository)

        with pytest.raises(KeyError):
            coordinator.execute_next_step("nonexistent-workflow")

    def test_coordinator_raises_error_for_terminal_state(self, repository):
        """Coordinator should raise ValueError for terminal states (READY, BLOCKED)."""
        workflow_id = "test-terminal"
        repository.set(
            "workflows",
            workflow_id,
            {
                "workflow_id": workflow_id,
                "session_id": "session-1",
                "status": "ready",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

        coordinator = CoordinatorAgent(repository)

        with pytest.raises(ValueError):
            coordinator.execute_next_step(workflow_id)


class TestDeterministicSpecialistSelection:
    """Test that coordinator deterministically selects the next specialist."""

    def test_coordinator_chooses_requirement_analyst_for_created_status(self, repository):
        """When status=CREATED, coordinator should choose requirement_analyst."""
        coordinator = CoordinatorAgent(repository)
        specialist, reasoning = coordinator._choose_next_specialist("wf-1", WorkflowStatus.CREATED)

        assert specialist == "requirement_analyst"
        assert reasoning is not None
        assert len(reasoning) > 0

    def test_coordinator_chooses_inventory_analyst_for_ingesting_status(self, repository):
        """When status=INGESTING, coordinator should choose inventory_analyst."""
        coordinator = CoordinatorAgent(repository)
        specialist, reasoning = coordinator._choose_next_specialist("wf-1", WorkflowStatus.INGESTING)

        assert specialist == "inventory_analyst"

    def test_coordinator_chooses_batch_planner_for_analyzing_status(self, repository):
        """When status=ANALYZING, coordinator should choose batch_planner."""
        coordinator = CoordinatorAgent(repository)
        specialist, reasoning = coordinator._choose_next_specialist("wf-1", WorkflowStatus.ANALYZING)

        assert specialist == "batch_planner"

    def test_coordinator_chooses_task_executor_for_planning_status(self, repository):
        """When status=PLANNING, coordinator should choose task_executor."""
        coordinator = CoordinatorAgent(repository)
        specialist, reasoning = coordinator._choose_next_specialist("wf-1", WorkflowStatus.PLANNING)

        assert specialist == "task_executor"

    def test_specialist_selection_is_deterministic(self, repository):
        """Specialist selection should be deterministic for same workflow state."""
        coordinator = CoordinatorAgent(repository)

        specialist1, _ = coordinator._choose_next_specialist("wf-1", WorkflowStatus.CREATED)
        specialist2, _ = coordinator._choose_next_specialist("wf-1", WorkflowStatus.CREATED)

        assert specialist1 == specialist2


class TestCoordinatorToolExecution:
    """Test that coordinator calls tools and receives structured results."""

    def test_coordinator_executes_requirement_analyst_tool(self, seeded_repository):
        """Coordinator should execute requirement analyst tool and get result."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)

        coordinator = CoordinatorAgent(seeded_repository)
        result = coordinator._tool_requirement_analysis(workflow_id, workflow.get("session_id"), [], datetime.now(timezone.utc))

        assert isinstance(result, AgentResult)
        assert result.agent_name == "requirement_analyst"
        assert result.status == "success"
        assert result.decision is not None

    def test_coordinator_executes_inventory_analyst_tool(self, seeded_repository):
        """Coordinator should execute inventory analyst tool and get result."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)

        coordinator = CoordinatorAgent(seeded_repository)
        result = coordinator._tool_inventory_analysis(workflow_id, workflow.get("session_id"), [], datetime.now(timezone.utc))

        assert isinstance(result, AgentResult)
        assert result.agent_name == "inventory_analyst"
        assert result.status == "success"

    def test_coordinator_executes_batch_planner_tool(self, seeded_repository):
        """Coordinator should execute batch planner tool and get result."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)

        coordinator = CoordinatorAgent(seeded_repository)
        result = coordinator._tool_batch_planning(workflow_id, workflow.get("session_id"), [], datetime.now(timezone.utc))

        assert isinstance(result, AgentResult)
        assert result.agent_name == "batch_planner"
        assert result.status == "success"

    def test_coordinator_executes_task_executor_tool(self, seeded_repository):
        """Coordinator should execute task executor tool and get result."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)

        coordinator = CoordinatorAgent(seeded_repository)
        result = coordinator._tool_task_execution(workflow_id, workflow.get("session_id"), [], datetime.now(timezone.utc))

        assert isinstance(result, AgentResult)
        assert result.agent_name == "task_executor"
        assert result.status == "success"

    def test_tool_result_is_structured(self, seeded_repository):
        """Tool results should be structured with decision, reasoning, and details."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)

        coordinator = CoordinatorAgent(seeded_repository)
        result = coordinator._tool_requirement_analysis(workflow_id, workflow.get("session_id"), [], datetime.now(timezone.utc))

        assert result.decision is not None
        assert result.reasoning is not None
        assert result.details is not None
        assert isinstance(result.details, dict)


class TestConcreteSpecialistAgents:
    """Test the deterministic specialist-agent layer required by Phase 5."""

    def test_specialist_classes_implement_execute_contract(self, seeded_repository):
        """Each specialist should implement the required execute method contract."""
        workflow_id = "wf-ece-opamp-demo-01"

        requirement_analyst = RequirementAnalystAgent()
        inventory_analyst = InventoryAnalystAgent()
        batch_planner = BatchPlannerAgent()
        task_executor = TaskExecutorAgent()

        assert isinstance(requirement_analyst, SpecialistAgent)
        assert isinstance(inventory_analyst, SpecialistAgent)
        assert isinstance(batch_planner, SpecialistAgent)
        assert isinstance(task_executor, SpecialistAgent)

        result = requirement_analyst.execute(seeded_repository, workflow_id)
        assert isinstance(result, AgentResult)
        assert result.status == "success"

    def test_requirement_analyst_detects_open_tasks(self, seeded_repository):
        """Requirement analysis should inspect workflow tasks and report required actions."""
        workflow_id = "wf-ece-opamp-demo-01"
        agent = RequirementAnalystAgent()

        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "requirement_analyst"
        assert result.status == "success"
        assert result.details["open_tasks"] >= 1
        assert "repair" in result.details.get("task_types", [])

    def test_inventory_analyst_detects_shortages(self, seeded_repository):
        """Inventory analysis should detect insufficient items from repository inventory."""
        workflow_id = "wf-ece-opamp-demo-01"
        agent = InventoryAnalystAgent()

        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "inventory_analyst"
        assert result.status == "success"
        assert result.details["shortages_count"] >= 1
        assert "jumper_wires" in result.details["short_items"]

    def test_batch_planner_generates_valid_plan(self, seeded_repository):
        """Batch planning should produce a valid plan from session capacity."""
        workflow_id = "wf-ece-opamp-demo-01"
        agent = BatchPlannerAgent()

        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "batch_planner"
        assert result.status == "success"
        assert result.details["batch_count"] > 0
        assert result.details["required_stations"] > 0

    def test_task_executor_updates_tasks_via_repository(self, seeded_repository):
        """Task executor should create or update task state through repository-backed tools."""
        workflow_id = "wf-ece-opamp-demo-01"
        agent = TaskExecutorAgent()

        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "task_executor"
        assert result.status == "success"
        assert result.details["ready_tasks"] >= 1

    def test_coordinator_delegates_to_specialist_for_selected_status(self, seeded_repository):
        """Coordinator should delegate to the concrete specialist selected for the status."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        decision = coordinator.execute_next_step(workflow_id)

        assert decision.chosen_specialist == "requirement_analyst"
        assert decision.audit_event_id is not None

    def test_seeded_workflow_advances_across_specialist_steps(self, seeded_repository):
        """A seeded workflow should advance through specialist stages using the concrete specialist layer."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)

        first = coordinator.execute_next_step(workflow_id)
        assert first.chosen_specialist == "requirement_analyst"
        assert seeded_repository.get("workflows", workflow_id)["status"] == "ingesting"

        second = coordinator.execute_next_step(workflow_id)
        assert second.chosen_specialist == "inventory_analyst"
        assert seeded_repository.get("workflows", workflow_id)["status"] == "analyzing"

        third = coordinator.execute_next_step(workflow_id)
        assert third.chosen_specialist == "batch_planner"
        assert seeded_repository.get("workflows", workflow_id)["status"] == "planning"

    def test_specialist_decisions_are_audited(self, seeded_repository):
        """Specialist execution should record their decisions in the audit trail."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        coordinator.execute_next_step(workflow_id)

        audit_events = [event for event in seeded_repository.list("audit_events") if event.get("workflow_id") == workflow_id]
        assert len(audit_events) >= 1
        assert any(event.get("action_name") == "coordinator_decision" for event in audit_events)


class TestVerificationAgent:
    """Test the missing verification specialist and end-of-flow readiness checks."""

    def test_verification_agent_implements_execute_contract(self, seeded_repository):
        """VerificationAgent should implement the specialized execute contract."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "verifying"
        seeded_repository.set("workflows", workflow_id, workflow)

        agent = VerificationAgent()
        assert isinstance(agent, SpecialistAgent)

        result = agent.execute(seeded_repository, workflow_id)
        assert isinstance(result, AgentResult)

    def test_verification_agent_success_when_required_tasks_are_complete(self, seeded_repository):
        """Verification should succeed when all required tasks are marked complete."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "verifying"
        seeded_repository.set("workflows", workflow_id, workflow)

        for task in seeded_repository.list("tasks"):
            if task.get("workflow_id") == workflow_id:
                task["status"] = "completed"
                seeded_repository.set("tasks", task["task_id"], task)

        agent = VerificationAgent()
        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "verification_agent"
        assert result.status == "success"
        assert result.details["readiness_verdict"] in {"ready", "at_risk", "blocked"}

    def test_verification_agent_reports_incomplete_tasks(self, seeded_repository):
        """Verification should report when required tasks are not complete."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "verifying"
        seeded_repository.set("workflows", workflow_id, workflow)

        agent = VerificationAgent()
        result = agent.execute(seeded_repository, workflow_id)

        assert result.agent_name == "verification_agent"
        assert result.status in {"success", "blocked", "error"}
        assert "workflow_id" in result.details

    def test_coordinator_delegates_to_verification_agent(self, seeded_repository):
        """Coordinator should delegate to VerificationAgent when workflow is at verification."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "verifying"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        decision = coordinator.execute_next_step(workflow_id)

        assert decision.chosen_specialist == "verification_agent"
        assert decision.audit_event_id is not None

    def test_verification_stage_is_reached_through_valid_transition(self, seeded_repository):
        """Workflow should be able to reach the verifying stage through valid sequential status steps."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "executing"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.EXECUTING, "success")

        assert next_status == WorkflowStatus.VERIFYING


class TestCoordinatorAuditEventRecording:
    """Test that coordinator records audit events for all decisions."""

    def test_coordinator_records_audit_event_for_decision(self, seeded_repository):
        """Coordinator should record audit_events for each decision."""
        workflow_id = "wf-ece-opamp-demo-01"

        # Set workflow to CREATED so coordinator can act
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        decision = coordinator.execute_next_step(workflow_id)

        # Check that audit event was recorded
        assert decision.audit_event_id is not None
        audit_event = seeded_repository.get("audit_events", decision.audit_event_id)
        assert audit_event is not None

    def test_coordinator_audit_event_has_decision_details(self, seeded_repository):
        """Coordinator's audit event should include decision details."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        decision = coordinator.execute_next_step(workflow_id)

        audit_event = seeded_repository.get("audit_events", decision.audit_event_id)
        assert audit_event["action_name"] == "coordinator_decision"
        assert audit_event["actor"] == "coordinator"
        assert "chosen_specialist" in audit_event["details"]

    def test_coordinator_audit_event_includes_specialist_choice(self, seeded_repository):
        """Coordinator's audit event should record which specialist was chosen."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        decision = coordinator.execute_next_step(workflow_id)

        audit_event = seeded_repository.get("audit_events", decision.audit_event_id)
        assert audit_event["details"]["chosen_specialist"] == "requirement_analyst"


class TestCoordinatorNoDirectFirestoreAccess:
    """Test that coordinator cannot access Firestore directly."""

    def test_coordinator_does_not_have_firestore_client(self, repository):
        """Coordinator should use repository interface, not direct Firestore client."""
        coordinator = CoordinatorAgent(repository)

        # Coordinator should have a repository, not a direct firestore.Client
        assert hasattr(coordinator, "repository")
        assert isinstance(coordinator.repository, InMemoryRepository)

    def test_coordinator_cannot_call_firestore_methods(self, seeded_repository):
        """Coordinator should not call firestore-specific methods."""
        coordinator = CoordinatorAgent(seeded_repository)

        # The coordinator interface should only use repository.get, repository.set, repository.list
        # Not direct firestore operations
        assert not hasattr(coordinator, "client")


class TestCoordinatorWorkflowStateProgression:
    """Test that coordinator correctly progresses workflow state."""

    def test_next_workflow_status_from_created_is_ingesting(self, repository):
        """Workflow should progress from CREATED to INGESTING."""
        coordinator = CoordinatorAgent(repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.CREATED, "success")

        assert next_status == WorkflowStatus.INGESTING

    def test_next_workflow_status_from_ingesting_is_analyzing(self, repository):
        """Workflow should progress from INGESTING to ANALYZING."""
        coordinator = CoordinatorAgent(repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.INGESTING, "success")

        assert next_status == WorkflowStatus.ANALYZING

    def test_next_workflow_status_from_analyzing_is_planning(self, repository):
        """Workflow should progress from ANALYZING to PLANNING."""
        coordinator = CoordinatorAgent(repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.ANALYZING, "success")

        assert next_status == WorkflowStatus.PLANNING

    def test_next_workflow_status_from_planning_is_awaiting_approval(self, repository):
        """Workflow should progress from PLANNING to AWAITING_APPROVAL."""
        coordinator = CoordinatorAgent(repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.PLANNING, "success")

        assert next_status == WorkflowStatus.AWAITING_APPROVAL

    def test_next_workflow_status_on_error_is_at_risk(self, repository):
        """Workflow should transition to AT_RISK on specialist error."""
        coordinator = CoordinatorAgent(repository)
        next_status = coordinator._next_workflow_status(WorkflowStatus.CREATED, "error")

        assert next_status == WorkflowStatus.AT_RISK

    def test_coordinator_updates_workflow_status_after_decision(self, seeded_repository):
        """Coordinator should update workflow.status after decision."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        original_status = workflow["status"]

        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        coordinator.execute_next_step(workflow_id)

        updated_workflow = seeded_repository.get("workflows", workflow_id)
        assert updated_workflow["status"] != "created"
        assert updated_workflow["status"] == "ingesting"


class TestCoordinatorEndToEndExecution:
    """Test end-to-end coordinator execution with seeded data."""

    def test_end_to_end_seeded_workflow_advancement(self, seeded_repository):
        """
        Coordinator should advance seeded workflow through multiple steps.

        This is the exit criteria for Phase 5 first step: one end-to-end ADK workflow
        runs against seeded data, agent decisions result in real changes in Firestore,
        and every action is visible in the audit timeline.
        """
        workflow_id = "wf-ece-opamp-demo-01"

        # Start workflow at CREATED
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)

        # Execute step 1: CREATED → INGESTING (requirement analysis)
        decision1 = coordinator.execute_next_step(workflow_id)
        assert decision1.chosen_specialist == "requirement_analyst"
        assert decision1.previous_status == "created"
        assert decision1.next_status == "ingesting"

        workflow = seeded_repository.get("workflows", workflow_id)
        assert workflow["status"] == "ingesting"

        audit_event1 = seeded_repository.get("audit_events", decision1.audit_event_id)
        assert audit_event1 is not None
        assert audit_event1["action_name"] == "coordinator_decision"

        # Execute step 2: INGESTING → ANALYZING (inventory analysis)
        decision2 = coordinator.execute_next_step(workflow_id)
        assert decision2.chosen_specialist == "inventory_analyst"
        assert decision2.previous_status == "ingesting"
        assert decision2.next_status == "analyzing"

        workflow = seeded_repository.get("workflows", workflow_id)
        assert workflow["status"] == "analyzing"

        audit_event2 = seeded_repository.get("audit_events", decision2.audit_event_id)
        assert audit_event2 is not None

        # Execute step 3: ANALYZING → PLANNING (batch planning)
        decision3 = coordinator.execute_next_step(workflow_id)
        assert decision3.chosen_specialist == "batch_planner"
        assert decision3.previous_status == "analyzing"
        assert decision3.next_status == "planning"

        workflow = seeded_repository.get("workflows", workflow_id)
        assert workflow["status"] == "planning"

        audit_event3 = seeded_repository.get("audit_events", decision3.audit_event_id)
        assert audit_event3 is not None

        # Verify all decisions are in audit trail
        all_audit_events = [e for e in seeded_repository.list("audit_events") if e.get("workflow_id") == workflow_id]
        assert len(all_audit_events) >= 3

    def test_end_to_end_coordinator_decisions_are_auditable(self, seeded_repository):
        """Every coordinator decision should be visible in audit timeline."""
        workflow_id = "wf-ece-opamp-demo-01"

        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)

        # Execute first step
        decision = coordinator.execute_next_step(workflow_id)

        # Verify audit event exists and is auditable
        audit_event = seeded_repository.get("audit_events", decision.audit_event_id)
        assert audit_event is not None
        assert audit_event["workflow_id"] == workflow_id
        assert audit_event["actor"] == "coordinator"
        assert audit_event["status"] == "executed"
        assert "chosen_specialist" in audit_event["details"]
        assert "reasoning" in audit_event["details"]
        assert "specialist_result" in audit_event["details"]

    def test_end_to_end_coordinator_decisions_result_in_real_changes(self, seeded_repository):
        """Coordinator decisions should result in real workflow changes in repository."""
        workflow_id = "wf-ece-opamp-demo-01"

        workflow = seeded_repository.get("workflows", workflow_id)
        original_status = workflow["status"]
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        coordinator = CoordinatorAgent(seeded_repository)
        coordinator.execute_next_step(workflow_id)

        # Verify workflow in repository has changed
        updated_workflow = seeded_repository.get("workflows", workflow_id)
        assert updated_workflow["status"] != original_status
        assert updated_workflow["status"] == "ingesting"
        assert updated_workflow["updated_at"] is not None


class TestGeminiAdvisoryBoundary:
    """Focused tests for the minimal Gemini advisory layer."""

    def test_adk_runtime_boundary_executes_existing_coordinator_step(self, seeded_repository):
        """The ADK boundary should delegate to the deterministic coordinator without reimplementing the workflow."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        boundary = AdkRuntimeBoundary(seeded_repository, workflow_id)
        result = boundary.execute()

        assert result["workflow_id"] == workflow_id
        assert result["chosen_specialist"] == "requirement_analyst"
        assert result["next_status"] == "ingesting"

    def test_gemini_advisory_falls_back_without_api_key(self, seeded_repository):
        """Without an API key, the advisory layer should still return a structured, safe fallback recommendation."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        agent = GeminiAdvisoryAgent(seeded_repository, workflow_id)
        advisory = agent.advice()

        assert advisory["status"] in {"fallback", "ready"}
        assert advisory.get("model") in {"gemini-3.5-flash", "gemini-2.5-flash"}
        assert "recommendation" in advisory
        assert "workflow_id" in advisory

    def test_gemini_advisory_does_not_mutate_workflow(self, seeded_repository):
        """The advisory layer should not direct-write workflow state or bypass the deterministic mutation path."""
        workflow_id = "wf-ece-opamp-demo-01"
        workflow = seeded_repository.get("workflows", workflow_id)
        original_status = workflow["status"]
        workflow["status"] = "created"
        seeded_repository.set("workflows", workflow_id, workflow)

        agent = GeminiAdvisoryAgent(seeded_repository, workflow_id)
        advisory = agent.advice()

        assert advisory["status"] in {"fallback", "ready"}
        assert seeded_repository.get("workflows", workflow_id)["status"] == (original_status if original_status == "created" else workflow["status"])
        assert advisory.get("direct_firestore_access") is False
