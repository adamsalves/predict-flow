"""Domain models (issue #7). Importing this package registers all tables."""

from app.models.base import (
    Base,
    BatchItemStatus,
    BatchKind,
    BatchStatus,
    DataOrigin,
    JsonScalar,
    JsonValue,
)
from app.models.batch import Batch, BatchItem
from app.models.churn_prediction import ChurnPrediction
from app.models.customer import Customer
from app.models.customer_import import CustomerImport, ImportStatus
from app.models.customer_service import CustomerService
from app.models.outcome_idempotency import OutcomeIdempotency
from app.models.retention_action import (
    ActionDecision,
    ActionEventType,
    ActionIdempotencyOperation,
    ActionStatus,
    ActionType,
    RetentionAction,
    RetentionActionEvent,
    RetentionActionIdempotency,
)

__all__ = [
    "ActionDecision",
    "ActionEventType",
    "ActionIdempotencyOperation",
    "ActionStatus",
    "ActionType",
    "Base",
    "Batch",
    "BatchItem",
    "BatchItemStatus",
    "BatchKind",
    "BatchStatus",
    "ChurnPrediction",
    "Customer",
    "CustomerImport",
    "CustomerService",
    "DataOrigin",
    "ImportStatus",
    "JsonScalar",
    "JsonValue",
    "OutcomeIdempotency",
    "RetentionAction",
    "RetentionActionEvent",
    "RetentionActionIdempotency",
]
