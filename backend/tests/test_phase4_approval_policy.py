"""
Phase 4 Tests: Centralized Permitted-Action Policy and Approval Enforcement
Tests cover:
- Permitted action registry initialization and operations
- Non-permitted action rejection before mutation
- Action blocked without approval
- Approved action succeeds
- Repeated request does not duplicate the mutation (idempotency)
- Structured result format
- Audit event recording
- Invalid approval/action data handling
"""

from datetime import datetime, timezone

import pytest

from app.models import (
    ApprovalRequest,
    ApprovalSensitiveActionResult,
    ApprovalStatus,
    AuditEvent,
    PermittedAction,
)
from app.repositories.memory import InMemoryRepository
from app.tools.deterministic import (
    approve_approval_request,
    enforce_permitted_action,
    get_permitted_action_registry,
    record_audit_event,
    request_human_approval,
)


@pytest.fixture
def repository():
    """Create a fresh repository for each test"""
    repo = InMemoryRepository()
    # Create a workflow for testing
    repo.set(
        "workflows",
        "test-workflow-id",
        {
            "workflow_id": "test-workflow-id",
            "session_id": "test-session-id",
            "status": "planning",
            "current_step": "approval",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return repo


class TestPermittedActionRegistry:
    """Test the PermittedActionRegistry functionality"""

    def test_registry_has_default_permitted_actions(self):
        """Registry should have built-in actions on initialization"""
        registry = get_permitted_action_registry()
        actions = registry.list_actions()
        assert len(actions) >= 4
        action_ids = [a.action_id for a in actions]
        assert "workflow_execute" in action_ids
        assert "task_complete" in action_ids
        assert "schedule_procurement" in action_ids
        assert "schedule_repair" in action_ids

    def test_is_permitted_returns_true_for_registered_action(self):
        """is_permitted should return True for registered actions"""
        registry = get_permitted_action_registry()
        assert registry.is_permitted("workflow_execute") is True
        assert registry.is_permitted("task_complete") is True

    def test_is_permitted_returns_false_for_unregistered_action(self):
        """is_permitted should return False for actions not in registry"""
        registry = get_permitted_action_registry()
        assert registry.is_permitted("non_existent_action") is False
        assert registry.is_permitted("invalid_id") is False

    def test_requires_approval_returns_true_for_default_actions(self):
        """Default actions should require approval"""
        registry = get_permitted_action_registry()
        assert registry.requires_approval("workflow_execute") is True
        assert registry.requires_approval("task_complete") is True
        assert registry.requires_approval("schedule_procurement") is True

    def test_register_new_action(self):
        """Should be able to register new actions"""
        registry = get_permitted_action_registry()
        new_action = PermittedAction(
            action_id="custom_action",
            action_name="perform_custom_action",
            description="A custom action for testing",
            requires_approval=True,
            created_at=datetime.now(timezone.utc),
        )
        registry.register_action(new_action)
        assert registry.is_permitted("custom_action") is True
        assert registry.get_action("custom_action") == new_action

    def test_get_action_returns_action_details(self):
        """get_action should return the full action object"""
        registry = get_permitted_action_registry()
        action = registry.get_action("workflow_execute")
        assert action is not None
        assert action.action_id == "workflow_execute"
        assert action.requires_approval is True

    def test_get_action_returns_none_for_nonexistent_action(self):
        """get_action should return None for unregistered actions"""
        registry = get_permitted_action_registry()
        assert registry.get_action("nonexistent_action") is None


class TestNonPermittedActionRejection:
    """Test that non-permitted actions are rejected before mutation"""

    def test_non_permitted_action_is_blocked_before_mutation(self, repository):
        """Non-permitted action should be rejected with blocked status"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="illegal_action",
            action_name="perform_illegal_action",
            requested_by="supervisor",
            reason="Testing illegal action",
            idempotency_key="test:illegal:1",
        )

        assert result.status == "blocked"
        assert result.error_message is not None
        assert "not in the permitted-action registry" in result.error_message
        assert result.audit_event_id is not None

    def test_blocked_action_does_not_mutate(self, repository):
        """Blocked action should not create mutations in the repository"""
        initial_mutation_count = len(list(repository.list("mutations")))

        enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="illegal_action",
            action_name="perform_illegal_action",
            requested_by="supervisor",
            reason="Testing illegal action",
            idempotency_key="test:illegal:2",
        )

        final_mutation_count = len(list(repository.list("mutations")))
        assert final_mutation_count == initial_mutation_count

    def test_blocked_action_audit_event_is_recorded(self, repository):
        """Audit event should be recorded for blocked action"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="illegal_action",
            action_name="perform_illegal_action",
            requested_by="supervisor",
            reason="Testing illegal action",
            idempotency_key="test:illegal:3",
        )

        audit_event = repository.get("audit_events", result.audit_event_id)
        assert audit_event is not None
        assert audit_event["status"] == "blocked"
        assert audit_event["action_id"] == "illegal_action"
        assert audit_event["action_name"] == "perform_illegal_action"
        assert audit_event["details"]["reason"] == "Action not permitted"


class TestApprovalRequiredAction:
    """Test approval-required actions"""

    def test_approval_required_action_pending_without_approval(self, repository):
        """Action without approval should have pending status"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:approval:pending",
        )

        assert result.status == "pending"
        assert result.approval_id is not None
        assert result.approval_status == ApprovalStatus.PENDING

    def test_approved_action_succeeds(self, repository):
        """Action with approval should succeed"""
        # First request approval
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:approval:success",
        )

        assert result1.status == "pending"
        approval_id = result1.approval_id

        # Approve the action
        approve_approval_request(
            repository,
            approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Workflow is ready",
        )

        # Now enforce the action again - it should be approved
        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:approval:success",
        )

        assert result2.status == "approved"
        assert result2.approval_status == ApprovalStatus.APPROVED

    def test_rejected_approval_blocks_action(self, repository):
        """Rejected approval should block the action"""
        # First request approval
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:approval:reject",
        )

        approval_id = result1.approval_id

        # Reject the action
        approve_approval_request(
            repository,
            approval_id,
            decision=ApprovalStatus.REJECTED,
            decided_by="director",
            decision_reason="Workflow needs more planning",
        )

        # Now enforce the action again - it should still be blocked
        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:approval:reject",
        )

        # With same idempotency key, it should get the same approval
        assert result2.approval_status == ApprovalStatus.REJECTED


class TestIdempotentExecution:
    """Test idempotent execution of mutations"""

    def test_repeated_request_does_not_duplicate_mutation(self, repository):
        """Same mutation with same idempotency key should only execute once"""

        def mock_mutation(repo):
            return {"executed": True, "timestamp": datetime.now(timezone.utc).isoformat()}

        # First request with approval
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:idempotent:1",
            mutation_fn=mock_mutation,
        )

        approval_id = result1.approval_id

        # Approve it
        approve_approval_request(
            repository,
            approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        # Execute the mutation
        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:idempotent:1",
            mutation_fn=mock_mutation,
        )

        assert result2.status == "approved"
        assert result2.execution_result is not None
        timestamp1 = result2.execution_result.get("timestamp")

        # Request the same action again - should return cached result
        result3 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute workflow",
            idempotency_key="test:idempotent:1",
            mutation_fn=mock_mutation,
        )

        assert result3.status == "approved"
        timestamp2 = result3.execution_result.get("timestamp")
        assert timestamp1 == timestamp2  # Same timestamp = same execution

    def test_different_idempotency_keys_execute_separately(self, repository):
        """Different idempotency keys should execute as separate mutations"""

        call_count = 0

        def counting_mutation(repo):
            nonlocal call_count
            call_count += 1
            return {"execution_number": call_count}

        # First mutation
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Task complete",
            idempotency_key="test:diff:1",
            mutation_fn=counting_mutation,
        )

        approval_id1 = result1.approval_id
        approve_approval_request(
            repository,
            approval_id1,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Task complete",
            idempotency_key="test:diff:1",
            mutation_fn=counting_mutation,
        )

        # Second mutation with different key
        result3 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Task complete",
            idempotency_key="test:diff:2",
            mutation_fn=counting_mutation,
        )

        approval_id3 = result3.approval_id
        approve_approval_request(
            repository,
            approval_id3,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        result4 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Task complete",
            idempotency_key="test:diff:2",
            mutation_fn=counting_mutation,
        )

        assert result2.execution_result["execution_number"] == 1
        assert result4.execution_result["execution_number"] == 2


class TestStructuredResult:
    """Test structured result format"""

    def test_approval_sensitive_action_result_has_all_fields(self, repository):
        """Result should have all required fields"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:result:1",
        )

        assert isinstance(result, ApprovalSensitiveActionResult)
        assert result.action_id == "workflow_execute"
        assert result.action_name == "execute_workflow"
        assert result.workflow_id == "test-workflow-id"
        assert result.status in ["allowed", "blocked", "pending", "approved"]
        assert result.idempotency_key is not None

    def test_blocked_result_includes_error_message(self, repository):
        """Blocked result should include error details"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="illegal_action",
            action_name="illegal_action",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:error:1",
        )

        assert result.status == "blocked"
        assert result.error_message is not None
        assert len(result.error_message) > 0

    def test_executed_result_includes_execution_details(self, repository):
        """Executed result should include execution details"""

        def test_mutation(repo):
            return {"status": "success", "value": 42}

        # Request and approve
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:exec:1",
            mutation_fn=test_mutation,
        )

        approve_approval_request(
            repository,
            result1.approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        # Execute
        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:exec:1",
            mutation_fn=test_mutation,
        )

        assert result2.execution_result is not None
        assert result2.execution_result["status"] == "success"
        assert result2.execution_result["value"] == 42
        assert result2.executed_at is not None


class TestAuditEventRecording:
    """Test audit event recording"""

    def test_audit_event_recorded_for_blocked_action(self, repository):
        """Audit event should be created for blocked actions"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="illegal_action",
            action_name="illegal_action",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:audit:blocked",
        )

        audit_event = repository.get("audit_events", result.audit_event_id)
        assert audit_event is not None
        assert audit_event["status"] == "blocked"
        assert audit_event["workflow_id"] == "test-workflow-id"
        assert audit_event["action_id"] == "illegal_action"
        assert audit_event["actor"] == "supervisor"

    def test_audit_event_recorded_for_pending_approval(self, repository):
        """Audit event should be created for pending approvals"""
        result = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:audit:pending",
        )

        audit_event = repository.get("audit_events", result.audit_event_id)
        assert audit_event is not None
        assert audit_event["status"] == "pending"
        assert audit_event["details"]["approval_id"] == result.approval_id

    def test_audit_event_recorded_for_executed_action(self, repository):
        """Audit event should be created for executed actions"""

        def test_mutation(repo):
            return {"result": "ok"}

        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:audit:execute",
            mutation_fn=test_mutation,
        )

        approve_approval_request(
            repository,
            result1.approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:audit:execute",
            mutation_fn=test_mutation,
        )

        audit_event = repository.get("audit_events", result2.audit_event_id)
        assert audit_event is not None
        assert audit_event["status"] == "executed"
        assert audit_event["details"]["result"]["result"] == "ok"

    def test_record_audit_event_function_works_directly(self, repository):
        """record_audit_event should work independently"""
        event = AuditEvent(
            workflow_id="test-workflow-id",
            action_name="test_action",
            action_id="test_action_id",
            actor="test_actor",
            status="executed",
            details={"test": "detail"},
            created_at=datetime.now(timezone.utc),
        )

        recorded = record_audit_event(repository, event)
        assert recorded.audit_id is not None

        retrieved = repository.get("audit_events", recorded.audit_id)
        assert retrieved["action_name"] == "test_action"
        assert retrieved["status"] == "executed"


class TestErrorHandling:
    """Test error handling and validation"""

    def test_missing_workflow_raises_error(self, repository):
        """Should raise error if workflow doesn't exist"""
        with pytest.raises(KeyError):
            enforce_permitted_action(
                repository,
                workflow_id="nonexistent-workflow",
                action_id="workflow_execute",
                action_name="execute_workflow",
                requested_by="supervisor",
                reason="Test",
                idempotency_key="test:error:workflow",
            )

    def test_invalid_approval_data_raises_error(self, repository):
        """Should raise error if approval data is invalid"""
        with pytest.raises(ValueError):
            record_audit_event(
                repository,
                AuditEvent(
                    workflow_id="",  # Missing workflow_id
                    action_name="test",
                    action_id="test",
                    actor="actor",
                    status="executed",
                    created_at=datetime.now(timezone.utc),
                ),
            )

    def test_mutation_exception_is_handled_gracefully(self, repository):
        """Mutation exception should be caught and result in blocked status"""

        def failing_mutation(repo):
            raise RuntimeError("Mutation failed!")

        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:error:mutation",
            mutation_fn=failing_mutation,
        )

        approve_approval_request(
            repository,
            result1.approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved",
        )

        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="task_complete",
            action_name="complete_task",
            requested_by="supervisor",
            reason="Test",
            idempotency_key="test:error:mutation",
            mutation_fn=failing_mutation,
        )

        assert result2.status == "blocked"
        assert result2.error_message is not None
        assert "Mutation execution failed" in result2.error_message


class TestIntegrationScenarios:
    """Test complete workflow scenarios"""

    def test_complete_workflow_with_approval_and_execution(self, repository):
        """Test complete workflow from request to execution"""

        execution_log = []

        def record_execution(repo):
            execution_log.append("executed")
            return {"executed": True}

        # Step 1: Request action (should be pending)
        result1 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute",
            idempotency_key="test:integration:1",
            mutation_fn=record_execution,
        )

        assert result1.status == "pending"
        assert len(execution_log) == 0

        # Step 2: Approve the action
        approve_approval_request(
            repository,
            result1.approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by="director",
            decision_reason="Approved for execution",
        )

        # Step 3: Execute the action
        result2 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute",
            idempotency_key="test:integration:1",
            mutation_fn=record_execution,
        )

        assert result2.status == "approved"
        assert len(execution_log) == 1
        assert result2.execution_result["executed"] is True

        # Step 4: Repeat the request - should get cached result
        result3 = enforce_permitted_action(
            repository,
            workflow_id="test-workflow-id",
            action_id="workflow_execute",
            action_name="execute_workflow",
            requested_by="supervisor",
            reason="Ready to execute",
            idempotency_key="test:integration:1",
            mutation_fn=record_execution,
        )

        assert result3.status == "approved"
        assert len(execution_log) == 1  # Should still be 1, not 2
