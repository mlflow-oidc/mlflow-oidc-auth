import re
from typing import Any, Callable, Dict, Optional

from flask import Request, g, request
from mlflow.protos.model_registry_pb2 import (
    CreateModelVersion,
    CreateRegisteredModel,
    DeleteModelVersion,
    DeleteModelVersionTag,
    DeleteRegisteredModel,
    DeleteRegisteredModelAlias,
    DeleteRegisteredModelTag,
    GetLatestVersions,
    GetModelVersion,
    GetModelVersionByAlias,
    GetModelVersionDownloadUri,
    GetRegisteredModel,
    RenameRegisteredModel,
    SetModelVersionTag,
    SetRegisteredModelAlias,
    SetRegisteredModelTag,
    TransitionModelVersionStage,
    UpdateModelVersion,
    UpdateRegisteredModel,
)
from mlflow.protos.service_pb2 import (
    AttachModelToGatewayEndpoint,
    SearchRuns,
    SearchTraces,
    SearchTracesV3,
    GetTraceInfo,
    GetTraceInfoV3,
    GetTrace,
    BatchGetTraces,
    BatchGetTraceInfos,
    SetTraceTag,
    SetTraceTagV3,
    DeleteTraceTag,
    DeleteTraceTagV3,
    DeleteTraces,
    DeleteTracesV3,
    LinkTracesToRun,
    LinkPromptsToTrace,
    StartTrace,
    StartTraceV3,
    EndTrace,
    CreateAssessment,
    UpdateAssessment,
    DeleteAssessment,
    GetAssessmentRequest,
    QueryTraceMetrics,
    CalculateTraceFilterCorrelation,
    CreateExperiment,
    CreateGatewayEndpoint,
    CreateGatewayEndpointBinding,
    CreateGatewayModelDefinition,
    CreateGatewaySecret,
    CreateLoggedModel,
    CreateRun,
    CreateWorkspace,
    DeleteExperiment,
    DeleteExperimentTag,
    DeleteGatewayEndpoint,
    DeleteGatewayEndpointBinding,
    DeleteGatewayEndpointTag,
    DeleteGatewayModelDefinition,
    DeleteGatewaySecret,
    DeleteLoggedModel,
    DeleteLoggedModelTag,
    DeleteRun,
    DeleteTag,
    DeleteWorkspace,
    DetachModelFromGatewayEndpoint,
    FinalizeLoggedModel,
    GetExperiment,
    GetExperimentByName,
    GetGatewayEndpoint,
    GetGatewayModelDefinition,
    GetGatewaySecretInfo,
    GetLoggedModel,
    GetMetricHistory,
    GetRun,
    GetWorkspace,
    ListArtifacts,
    ListGatewayEndpointBindings,
    ListLoggedModelArtifacts,
    ListWorkspaces,
    LogBatch,
    LogInputs,
    LogLoggedModelParamsRequest,
    LogOutputs,
    LogMetric,
    LogModel,
    LogParam,
    RestoreExperiment,
    RestoreRun,
    SetExperimentTag,
    SetGatewayEndpointTag,
    SetLoggedModelTags,
    SetTag,
    UpdateExperiment,
    UpdateGatewayEndpoint,
    UpdateGatewayModelDefinition,
    UpdateGatewaySecret,
    UpdateRun,
    UpdateWorkspace,
    RegisterScorer,
    ListScorers,
    GetScorer,
    DeleteScorer,
    ListScorerVersions,
    CreatePromptOptimizationJob,
    GetPromptOptimizationJob,
    SearchPromptOptimizationJobs,
    DeletePromptOptimizationJob,
    CancelPromptOptimizationJob,
    AddDatasetToExperiments,
    CreateDataset,
    DeleteDataset,
    DeleteDatasetRecords,
    DeleteDatasetTag,
    GetDataset,
    GetDatasetExperimentIds,
    GetDatasetRecords,
    RemoveDatasetFromExperiments,
    SearchEvaluationDatasets,
    SetDatasetTags,
    UpsertDatasetRecords,
)
from mlflow.protos.issues_pb2 import CreateIssue, GetIssue, SearchIssues, UpdateIssue
from mlflow.protos.label_schemas_pb2 import (
    CreateLabelSchema,
    DeleteLabelSchema,
    GetLabelSchema,
    GetLabelSchemaByName,
    ListLabelSchemas,
    UpdateLabelSchema,
)
from mlflow.protos.review_queues_pb2 import (
    AddItemsToReviewQueue,
    CreateReviewQueue,
    DeleteReviewQueue,
    GetOrCreateUserQueue,
    GetReviewQueue,
    GetReviewQueueByName,
    ListReviewQueueItems,
    ListReviewQueues,
    RemoveItemsFromReviewQueue,
    SetReviewQueueItemStatus,
    UpdateReviewQueue,
)

from mlflow.server.handlers import catch_mlflow_exception, get_endpoints

# Forward-compatible imports for Gateway Budget Policy protos.
# These protos may not exist in the installed MLflow version; when they
# become available they will be automatically picked up as admin-only handlers.
_BUDGET_POLICY_PROTOS: list = []
try:
    from mlflow.protos.service_pb2 import (
        CreateGatewayBudgetPolicy,
        UpdateGatewayBudgetPolicy,
        DeleteGatewayBudgetPolicy,
        GetGatewayBudgetPolicy,
        ListGatewayBudgetPolicies,
        ListGatewayBudgetWindows,
    )

    # Reads are admin-only as well: budget policies and their spend windows describe every
    # workspace's usage, and there is no per-tenant scoping to filter them by.
    _BUDGET_POLICY_PROTOS = [
        CreateGatewayBudgetPolicy,
        UpdateGatewayBudgetPolicy,
        DeleteGatewayBudgetPolicy,
        GetGatewayBudgetPolicy,
        ListGatewayBudgetPolicies,
        ListGatewayBudgetWindows,
    ]
except ImportError:
    # Budget RPCs exist only in newer MLflow releases; on older ones there is nothing to gate.
    pass

from mlflow_oidc_auth.bridge import get_fastapi_admin_status, get_fastapi_username
import mlflow_oidc_auth.responses as responses
from mlflow_oidc_auth.config import config
from mlflow_oidc_auth.store import store
from mlflow_oidc_auth.hooks.dual_spelling_guard import find_dual_spelling_collision, has_unexpected_get_body
from mlflow_oidc_auth.hooks.http_method import authorization_method
from mlflow_oidc_auth.hooks.route_policy import is_filtered_in_after_request, is_legitimately_open, strip_static_prefix
from mlflow_oidc_auth.logger import get_logger
from mlflow_oidc_auth.permissions import meets_workspace_creation_threshold, workspace_creation_requirement
from mlflow_oidc_auth.validators.review import enforce_review_queue_name_not_username
from mlflow_oidc_auth.validators import (
    validate_can_create_experiment,
    validate_can_delete_experiment,
    validate_can_delete_experiment_artifact_proxy,
    validate_can_delete_logged_model,
    validate_can_create_registered_model,
    validate_can_create_model_version,
    validate_can_create_logged_model,
    validate_can_delete_registered_model,
    validate_can_delete_registered_model_tag,
    validate_can_delete_run,
    validate_can_manage_experiment,
    validate_can_read_experiment,
    validate_can_read_experiment_artifact_proxy,
    validate_can_read_experiment_by_name,
    validate_can_read_logged_model,
    validate_can_read_registered_model,
    validate_can_read_run,
    validate_can_set_experiment_tag,
    validate_can_delete_experiment_tag,
    validate_can_update_experiment,
    validate_can_update_experiment_artifact_proxy,
    validate_can_update_logged_model,
    validate_can_update_registered_model,
    validate_can_set_registered_model_tag,
    validate_can_update_run,
    validate_can_log_metrics,
    validate_can_update_run_or_logged_model,
    validate_can_read_experiments_from_experiment_ids,
    validate_can_read_metric_history_bulk_interval,
    validate_can_read_traces_from_experiment_ids,
    validate_can_read_traces_from_trace_ids,
    validate_can_read_trace,
    validate_can_update_trace_from_experiment_id,
    validate_can_update_trace_from_run_id,
    validate_can_change_trace_tag,
    validate_can_end_trace,
    validate_can_update_trace,
    validate_can_delete_traces_from_experiment_id,
    validate_can_start_trace_v3,
    validate_can_delete_scorer,
    validate_can_register_scorer,
    validate_can_list_scorers,
    validate_can_read_scorer,
    validate_can_read_run_artifact,
    validate_can_update_run_artifact,
    validate_can_read_model_version_artifact,
    validate_can_read_trace_artifact,
    validate_can_read_metric_history_bulk,
    validate_can_search_datasets,
    validate_can_create_promptlab_run,
    validate_gateway_proxy,
    validate_can_invoke_scorer,
    validate_can_read_gateway_endpoint,
    validate_can_update_gateway_endpoint,
    validate_can_create_gateway_endpoint,
    validate_can_update_gateway_endpoint_config,
    validate_can_attach_model_to_gateway_endpoint,
    validate_can_delete_gateway_endpoint,
    validate_can_read_gateway_secret,
    validate_can_update_gateway_secret,
    validate_can_delete_gateway_secret,
    validate_can_read_gateway_model_definition,
    validate_can_update_gateway_model_definition,
    validate_can_create_gateway_model_definition,
    validate_can_delete_gateway_model_definition,
    validate_can_create_gateway,
    validate_can_create_workspace,
    validate_can_read_workspace,
    validate_can_update_workspace,
    validate_can_delete_workspace,
    validate_can_list_workspaces,
    validate_can_create_prompt_optimization_job,
    validate_can_read_prompt_optimization_job,
    validate_can_update_prompt_optimization_job,
    validate_can_delete_prompt_optimization_job,
    validate_can_read_dataset,
    validate_can_update_dataset,
    validate_can_delete_dataset,
    validate_can_create_dataset,
    validate_can_search_evaluation_datasets,
    validate_can_link_dataset_experiments,
    validate_can_read_issue,
    validate_can_update_issue,
    validate_can_create_issue,
    validate_can_search_issues,
    validate_can_invoke_issue_detection,
    validate_can_detect_issues,
    validate_can_invoke_genai_evaluate,
    validate_can_sync_issue_detection_schedule,
    validate_can_read_label_schema,
    validate_can_manage_label_schema,
    validate_can_create_review_queue,
    validate_can_get_or_create_user_queue,
    validate_can_view_review_queue,
    validate_can_view_review_queue_by_name,
    validate_can_update_review_queue,
    validate_can_delete_review_queue,
    validate_can_add_items_to_review_queue,
    validate_can_remove_items_from_review_queue,
    validate_can_set_review_queue_item_status,
    validate_can_read_job,
    validate_can_cancel_job,
    validate_can_update_online_scoring_config,
    validate_can_update_scorer_tags,
    validate_can_read_online_scoring_configs,
)


def _is_unprotected_route(path: str) -> bool:
    return path.startswith(
        (
            "/static",
            "/favicon.ico",
            "/health",
            "/metrics",
            "/docs",
            "/redoc",
            "/openapi.json",
        )
    )


def _deny_non_admin(_username: str) -> bool:
    """Sentinel validator that always denies non-admin users.

    Admin users are short-circuited before validators run in before_request_hook,
    so this function is only called for non-admin users and must always return False.
    """
    return False


def _allow_authenticated_gateway_config_read(_username: str) -> bool:
    """Allow any authenticated user to read MLflow's gateway configuration metadata (issue #366).

    Bound only to GET on ``gateway/supported-providers``, ``gateway/supported-models``,
    ``gateway/provider-config`` and ``gateway/secrets/config``. Unauthenticated requests never
    reach a validator (the hook returns 401 first), so returning True here means
    "authenticated", nothing more. These routes are safe to open:

    - ``supported-providers`` and ``supported-models`` list MLflow's packaged provider and
      model catalogue, narrowed only by the server-wide provider allowlist. They read no
      stored data and name no endpoint (issue #496). Non-admins need them to fill in the
      create-endpoint form.

    - ``provider-config`` is a static catalogue built from LiteLLM's provider metadata:
      auth-mode names, descriptions, and the *names* of the secret and config fields a
      provider needs. It reads no stored secret and no tenant resource. Non-admins need
      it to render the create-secret form, and creating gateway resources is already
      open to any authenticated user (``validate_can_create_gateway``).
    - ``secrets/config`` returns server-wide flags, not per-secret data. The response is
      reduced to an allowlist for non-admins by ``after_request`` (see
      ``_redact_gateway_secrets_config``), so the KEK-passphrase posture flag is never
      disclosed to them.

    MLflow's gateway page renders nothing but its setup guide unless ``secrets/config``
    returns ``secrets_available: true``, which is why a 403 here blanked the page for every
    non-admin even when ``endpoints/list`` returned their endpoints.
    """
    return True


def _get_auth_context() -> tuple[Optional[str], bool]:
    """Best-effort retrieval of auth context injected by FastAPI."""
    try:
        username = get_fastapi_username()
    except Exception:
        username = None

    try:
        is_admin = get_fastapi_admin_status()
    except Exception:
        is_admin = False

    return username, is_admin


BEFORE_REQUEST_HANDLERS = {
    # Routes for experiments
    # Creation gating is opt-in via RESTRICT_RESOURCE_CREATION; the validators are
    # no-ops (allow) unless the flag is set, so binding them is safe by default.
    CreateExperiment: validate_can_create_experiment,
    CreateRegisteredModel: validate_can_create_registered_model,
    GetExperiment: validate_can_read_experiment,
    GetExperimentByName: validate_can_read_experiment_by_name,
    DeleteExperiment: validate_can_delete_experiment,
    RestoreExperiment: validate_can_delete_experiment,
    UpdateExperiment: validate_can_update_experiment,
    SetExperimentTag: validate_can_set_experiment_tag,
    DeleteExperimentTag: validate_can_delete_experiment_tag,
    # Routes for runs
    CreateRun: validate_can_update_experiment,
    GetRun: validate_can_read_run,
    DeleteRun: validate_can_delete_run,
    RestoreRun: validate_can_delete_run,
    UpdateRun: validate_can_update_run,
    # UPDATE on the run, plus UPDATE on any logged model the metrics are written to.
    LogMetric: validate_can_log_metrics,
    LogBatch: validate_can_log_metrics,
    # Attach datasets / logged-model outputs to a run: a write on that run (#291).
    LogInputs: validate_can_update_run,
    LogOutputs: validate_can_update_run,
    LogModel: validate_can_update_run,
    SetTag: validate_can_update_run,
    DeleteTag: validate_can_update_run,
    LogParam: validate_can_update_run,
    GetMetricHistory: validate_can_read_run,
    ListArtifacts: validate_can_read_run,
    # Search runs across experiments must require READ on every requested experiment (#259).
    SearchRuns: validate_can_read_experiments_from_experiment_ids,
    # Trace authorization (#259): a trace inherits its experiment's permission. These endpoints
    # were previously default-allow, leaking prompts/responses across tenants.
    # Reads (scoped by experiment_ids / v3 locations, or by trace id):
    SearchTraces: validate_can_read_traces_from_experiment_ids,
    SearchTracesV3: validate_can_read_traces_from_experiment_ids,
    QueryTraceMetrics: validate_can_read_traces_from_experiment_ids,
    CalculateTraceFilterCorrelation: validate_can_read_traces_from_experiment_ids,
    GetTraceInfo: validate_can_read_trace,
    GetTraceInfoV3: validate_can_read_trace,
    GetTrace: validate_can_read_trace,
    GetAssessmentRequest: validate_can_read_trace,
    BatchGetTraces: validate_can_read_traces_from_trace_ids,
    BatchGetTraceInfos: validate_can_read_traces_from_trace_ids,
    # Writes on an existing trace require UPDATE on its experiment:
    SetTraceTag: validate_can_change_trace_tag,
    SetTraceTagV3: validate_can_change_trace_tag,
    DeleteTraceTag: validate_can_change_trace_tag,
    DeleteTraceTagV3: validate_can_change_trace_tag,
    CreateAssessment: validate_can_update_trace,
    UpdateAssessment: validate_can_update_trace,
    DeleteAssessment: validate_can_update_trace,
    LinkPromptsToTrace: validate_can_update_trace,
    LinkTracesToRun: validate_can_update_trace_from_run_id,
    # Starting a trace writes into the destination experiment. v2 names it top-level; v3
    # nests it under trace_info.trace_location and may also name an EXISTING trace id,
    # which MLflow merges into rather than rejecting, so v3 has its own validator.
    StartTrace: validate_can_update_trace_from_experiment_id,
    StartTraceV3: validate_can_start_trace_v3,
    # Ending a v2 trace (PATCH /traces/<request_id>) mutates that trace.
    EndTrace: validate_can_end_trace,
    # Deletes require DELETE on the trace's experiment:
    DeleteTraces: validate_can_delete_traces_from_experiment_id,
    DeleteTracesV3: validate_can_delete_traces_from_experiment_id,
    # Routes for model registry
    GetRegisteredModel: validate_can_read_registered_model,
    DeleteRegisteredModel: validate_can_delete_registered_model,
    UpdateRegisteredModel: validate_can_update_registered_model,
    RenameRegisteredModel: validate_can_update_registered_model,
    GetLatestVersions: validate_can_read_registered_model,
    # UPDATE on the destination model plus READ on the run / logged model / registered
    # model the version is created from.
    CreateModelVersion: validate_can_create_model_version,
    GetModelVersion: validate_can_read_registered_model,
    DeleteModelVersion: validate_can_delete_registered_model,
    UpdateModelVersion: validate_can_update_registered_model,
    TransitionModelVersionStage: validate_can_update_registered_model,
    GetModelVersionDownloadUri: validate_can_read_registered_model,
    SetRegisteredModelTag: validate_can_set_registered_model_tag,
    DeleteRegisteredModelTag: validate_can_set_registered_model_tag,
    SetModelVersionTag: validate_can_set_registered_model_tag,
    DeleteModelVersionTag: validate_can_delete_registered_model_tag,
    SetRegisteredModelAlias: validate_can_update_registered_model,
    DeleteRegisteredModelAlias: validate_can_delete_registered_model,
    GetModelVersionByAlias: validate_can_read_registered_model,
    # Routes for scorers
    RegisterScorer: validate_can_register_scorer,
    ListScorers: validate_can_list_scorers,
    GetScorer: validate_can_read_scorer,
    DeleteScorer: validate_can_delete_scorer,
    ListScorerVersions: validate_can_read_scorer,
    # Routes for prompt optimization jobs (resolved via job_id → experiment_id)
    CreatePromptOptimizationJob: validate_can_create_prompt_optimization_job,
    GetPromptOptimizationJob: validate_can_read_prompt_optimization_job,
    SearchPromptOptimizationJobs: validate_can_read_experiment,
    DeletePromptOptimizationJob: validate_can_delete_prompt_optimization_job,
    CancelPromptOptimizationJob: validate_can_update_prompt_optimization_job,
    # Evaluation datasets inherit the permission of every experiment they are linked to.
    # A dataset linked to none is admin-only; creating or searching needs experiment_ids.
    CreateDataset: validate_can_create_dataset,
    GetDataset: validate_can_read_dataset,
    DeleteDataset: validate_can_delete_dataset,
    SearchEvaluationDatasets: validate_can_search_evaluation_datasets,
    SetDatasetTags: validate_can_update_dataset,
    DeleteDatasetTag: validate_can_update_dataset,
    UpsertDatasetRecords: validate_can_update_dataset,
    GetDatasetRecords: validate_can_read_dataset,
    DeleteDatasetRecords: validate_can_update_dataset,
    GetDatasetExperimentIds: validate_can_read_dataset,
    AddDatasetToExperiments: validate_can_link_dataset_experiments,
    RemoveDatasetFromExperiments: validate_can_link_dataset_experiments,
    # Issues belong to one experiment.
    CreateIssue: validate_can_create_issue,
    GetIssue: validate_can_read_issue,
    UpdateIssue: validate_can_update_issue,
    SearchIssues: validate_can_search_issues,
    # Label schemas and review queues belong to one experiment.
    CreateLabelSchema: validate_can_manage_experiment,
    GetLabelSchema: validate_can_read_label_schema,
    GetLabelSchemaByName: validate_can_read_experiment,
    ListLabelSchemas: validate_can_read_experiment,
    UpdateLabelSchema: validate_can_manage_label_schema,
    DeleteLabelSchema: validate_can_manage_label_schema,
    CreateReviewQueue: validate_can_create_review_queue,
    GetOrCreateUserQueue: validate_can_get_or_create_user_queue,
    GetReviewQueue: validate_can_view_review_queue,
    GetReviewQueueByName: validate_can_view_review_queue_by_name,
    # Narrowed in after_request for a caller without EDIT.
    ListReviewQueues: validate_can_read_experiment,
    UpdateReviewQueue: validate_can_update_review_queue,
    DeleteReviewQueue: validate_can_delete_review_queue,
    AddItemsToReviewQueue: validate_can_add_items_to_review_queue,
    RemoveItemsFromReviewQueue: validate_can_remove_items_from_review_queue,
    ListReviewQueueItems: validate_can_view_review_queue,
    SetReviewQueueItemStatus: validate_can_set_review_queue_item_status,
    # Routes for gateway endpoints
    # Creating or reconfiguring an endpoint also needs USE on every model definition it routes to.
    CreateGatewayEndpoint: validate_can_create_gateway_endpoint,
    GetGatewayEndpoint: validate_can_read_gateway_endpoint,
    UpdateGatewayEndpoint: validate_can_update_gateway_endpoint_config,
    DeleteGatewayEndpoint: validate_can_delete_gateway_endpoint,
    # Routes for gateway secrets
    CreateGatewaySecret: validate_can_create_gateway,
    GetGatewaySecretInfo: validate_can_read_gateway_secret,
    UpdateGatewaySecret: validate_can_update_gateway_secret,
    DeleteGatewaySecret: validate_can_delete_gateway_secret,
    # Routes for gateway model definitions
    # Creating or updating a model definition also needs USE on the secret it references.
    CreateGatewayModelDefinition: validate_can_create_gateway_model_definition,
    GetGatewayModelDefinition: validate_can_read_gateway_model_definition,
    UpdateGatewayModelDefinition: validate_can_update_gateway_model_definition,
    DeleteGatewayModelDefinition: validate_can_delete_gateway_model_definition,
    # Routes for gateway endpoint-model mappings
    AttachModelToGatewayEndpoint: validate_can_attach_model_to_gateway_endpoint,
    DetachModelFromGatewayEndpoint: validate_can_update_gateway_endpoint,
    # Routes for gateway endpoint bindings
    CreateGatewayEndpointBinding: validate_can_update_gateway_endpoint,
    DeleteGatewayEndpointBinding: validate_can_update_gateway_endpoint,
    ListGatewayEndpointBindings: validate_can_read_gateway_endpoint,
    # Routes for gateway endpoint tags
    SetGatewayEndpointTag: validate_can_update_gateway_endpoint,
    DeleteGatewayEndpointTag: validate_can_update_gateway_endpoint,
}

# Gateway Budget Policy protos are admin-only.  They are conditionally
# available (forward-compat), so we add them after the dict is defined.
for _bp in _BUDGET_POLICY_PROTOS:
    BEFORE_REQUEST_HANDLERS[_bp] = _deny_non_admin

# Presigned cloud-storage URLs for a run's artifacts (issue #289). MLflow resolves the run
# from the caller-supplied run_id and mints a URL straight to the bucket, so an upload URL
# needs UPDATE and a download URL READ on the run. Newer MLflow also accepts a logged
# model's model_id for uploads, so the upload validator requires UPDATE on every run and
# every logged model the request names, and denies a request naming neither. Every value
# in any source is authorized (the union rule, #285/#288). Looked up by name so an MLflow
# build without one of these protos still imports; without the proto there is no route.
from mlflow.protos import issues_pb2 as _issues_pb2
from mlflow.protos import service_pb2 as _service_pb2

for _proto_name, _validator in (
    ("CreatePresignedUploadUrl", validate_can_update_run_or_logged_model),
    ("CreatePresignedDownloadUrl", validate_can_read_run),
):
    if (_proto := getattr(_service_pb2, _proto_name, None)) is not None:
        BEFORE_REQUEST_HANDLERS[_proto] = _validator

# Issue detection runs (MLflow 3.19). A detection run is a run of its experiment: reading its
# status needs READ on the run, and cancelling it, which also stops its job, needs UPDATE.
for _proto_name, _validator in (
    ("DetectIssues", validate_can_detect_issues),
    ("GetIssueDetectionRun", validate_can_read_run),
    ("CancelIssueDetectionRun", validate_can_update_run),
):
    if (_proto := getattr(_issues_pb2, _proto_name, None)) is not None:
        BEFORE_REQUEST_HANDLERS[_proto] = _validator

# `mlflow.server.handlers.get_endpoints()` also includes non-protobuf endpoints like `/graphql`
# and Gateway discovery routes, whose handlers are *not* our auth validators. We must not treat
# those as validators (they don't accept `username`), otherwise the hook will crash at runtime.
_PROTO_VALIDATORS = set(BEFORE_REQUEST_HANDLERS.values())


logger = get_logger()


def _get_before_request_handler(request_class):
    return BEFORE_REQUEST_HANDLERS.get(request_class)


BEFORE_REQUEST_VALIDATORS = {
    (http_path, method): handler
    for http_path, handler, methods in get_endpoints(_get_before_request_handler)
    for method in methods
    if handler in _PROTO_VALIDATORS
}

from mlflow.server.handlers import _add_static_prefix, _get_ajax_path, _get_rest_path

# Flask routes (not part of Protobuf API)
GET_ARTIFACT = _add_static_prefix("/get-artifact")
UPLOAD_ARTIFACT = _get_ajax_path("/mlflow/upload-artifact")
GET_MODEL_VERSION_ARTIFACT = _add_static_prefix("/model-versions/get-artifact")
GET_TRACE_ARTIFACT = _get_ajax_path("/mlflow/get-trace-artifact")
GET_METRIC_HISTORY_BULK = _get_ajax_path("/mlflow/metrics/get-history-bulk")
GET_METRIC_HISTORY_BULK_INTERVAL = _get_ajax_path("/mlflow/metrics/get-history-bulk-interval")
GET_METRIC_HISTORY_BULK_INTERVAL_REST = _get_rest_path("/mlflow/metrics/get-history-bulk-interval")
SEARCH_DATASETS = _get_ajax_path("/mlflow/experiments/search-datasets")
CREATE_PROMPTLAB_RUN = _get_ajax_path("/mlflow/runs/create-promptlab-run")
GATEWAY_PROXY = _get_ajax_path("/mlflow/gateway-proxy")
# The gateway and scorer routes below are served under the 3.0 prefix, not 2.0. Getting the
# version wrong makes the entry dead: _find_validator matches on the exact path, so the real
# endpoint falls through unguarded rather than failing loudly. _assert_validator_paths_exist
# at the bottom of this module pins every constant here to a route MLflow actually registers.
INVOKE_SCORER = _get_ajax_path("/mlflow/scorer/invoke", version=3)
GATEWAY_SUPPORTED_PROVIDERS = _get_ajax_path("/mlflow/gateway/supported-providers", version=3)
GATEWAY_SUPPORTED_MODELS = _get_ajax_path("/mlflow/gateway/supported-models", version=3)
GATEWAY_PROVIDER_CONFIG = _get_ajax_path("/mlflow/gateway/provider-config", version=3)
GATEWAY_SECRETS_CONFIG = _get_ajax_path("/mlflow/gateway/secrets/config", version=3)

# Gateway guardrails control content filtering on gateway endpoints. MLflow registers these
# under both /api and /ajax-api with no authorization of its own; without an entry here they
# fall through the hook and any authenticated user can create, reconfigure, detach or delete
# a guardrail in any workspace. Admin-only, matching the treatment of gateway budgets.
GATEWAY_GUARDRAIL_OPERATIONS = (
    "create",
    "get",
    "list",
    "delete",
    "add-to-endpoint",
    "remove-from-endpoint",
    "list-for-endpoint",
    "update-config",
)


# Flask routes (no proto mapping)
BEFORE_REQUEST_VALIDATORS.update(
    {
        (GET_ARTIFACT, "GET"): validate_can_read_run_artifact,
        (UPLOAD_ARTIFACT, "POST"): validate_can_update_run_artifact,
        (GET_MODEL_VERSION_ARTIFACT, "GET"): validate_can_read_model_version_artifact,
        (GET_TRACE_ARTIFACT, "GET"): validate_can_read_trace_artifact,
        (GET_METRIC_HISTORY_BULK, "GET"): validate_can_read_metric_history_bulk,
        (
            GET_METRIC_HISTORY_BULK_INTERVAL,
            "GET",
        ): validate_can_read_metric_history_bulk_interval,
        (
            GET_METRIC_HISTORY_BULK_INTERVAL_REST,
            "GET",
        ): validate_can_read_metric_history_bulk_interval,
        (SEARCH_DATASETS, "POST"): validate_can_search_datasets,
        (CREATE_PROMPTLAB_RUN, "POST"): validate_can_create_promptlab_run,
        (GATEWAY_PROXY, "GET"): validate_gateway_proxy,
        (GATEWAY_PROXY, "POST"): validate_gateway_proxy,
        # Scorer invocation is authorized on the experiment MLflow's handler acts on, not
        # on a gateway endpoint — it never reads one (issue #288). MLflow registers this
        # route POST-only, so there is no GET entry to bind.
        (INVOKE_SCORER, "POST"): validate_can_invoke_scorer,
        # Gateway discovery and configuration reads are open to authenticated users (issues
        # #366, #496): the MLflow gateway page and its create forms cannot render for anyone
        # who gets a 403 here, and creating gateway resources is open to them. None of these
        # routes returns a secret value or another tenant's resource; secrets/config is further
        # reduced to an allowlist for non-admins in after_request. The discovery routes used to
        # share validate_gateway_proxy and then needed USE on an existing endpoint, which
        # refused the first endpoint's creator.
        (GATEWAY_SUPPORTED_PROVIDERS, "GET"): _allow_authenticated_gateway_config_read,
        (GATEWAY_SUPPORTED_MODELS, "GET"): _allow_authenticated_gateway_config_read,
        (GATEWAY_PROVIDER_CONFIG, "GET"): _allow_authenticated_gateway_config_read,
        (GATEWAY_SECRETS_CONFIG, "GET"): _allow_authenticated_gateway_config_read,
    }
)

# Gateway configuration writes stay admin-only. MLflow registers both config routes GET-only
# today, so these entries turn a would-be 405 into a 403 for non-admins — and keep any
# writer a future MLflow release adds on these paths denied by default rather than open.
BEFORE_REQUEST_VALIDATORS.update(
    {(path, method): _deny_non_admin for path in (GATEWAY_PROVIDER_CONFIG, GATEWAY_SECRETS_CONFIG) for method in ("POST", "PUT", "PATCH", "DELETE")}
)

# Gateway guardrails: admin-only on every method MLflow serves, under both prefixes.
BEFORE_REQUEST_VALIDATORS.update(
    {
        (path, method): _deny_non_admin
        for operation in GATEWAY_GUARDRAIL_OPERATIONS
        for path in (
            _get_ajax_path(f"/mlflow/gateway/guardrails/{operation}", version=3),
            _get_rest_path(f"/mlflow/gateway/guardrails/{operation}", version=3),
        )
        # MLflow serves these across GET/POST/DELETE/PATCH (update-config is PATCH); cover
        # every verb rather than the ones in use today, so a new one is denied by default.
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE")
    }
)


# MLflow's native model-registry webhooks (/{api,ajax-api}/2.0/mlflow/webhooks*). Delivery
# is filtered by event type only, with no tenant scoping, so a webhook registered by one
# user receives every tenant's registry events; update/delete/test act on any webhook by
# id. This plugin already offers its own admin-managed webhook API, so MLflow's is
# admin-only (#291), matching the gateway guardrail routes above. Derived from the real
# routing table so every prefix and sub-route MLflow registers is covered.
MLFLOW_WEBHOOK_ROUTE_MARKER = "/mlflow/webhooks"


def _mlflow_webhook_route_paths() -> list[str]:
    """Every Flask rule MLflow registers for its native webhook API."""
    from mlflow.server import app as mlflow_flask_app

    return sorted({str(rule) for rule in mlflow_flask_app.url_map.iter_rules() if MLFLOW_WEBHOOK_ROUTE_MARKER in str(rule)})


BEFORE_REQUEST_VALIDATORS.update(
    {
        (path, method): _deny_non_admin
        for path in _mlflow_webhook_route_paths()
        # Every verb, not just the ones MLflow serves today, so a new one is denied by default.
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE")
    }
)


def _bind_non_proto_route(suffix: str, method: str, validator: Callable[[str], bool]) -> None:
    """Guard every spelling of a non-proto Flask route that MLflow actually registers.

    These routes have no protobuf message, so they are matched by exact path. MLflow serves
    several of them under more than one prefix and version, and some under a malformed one
    (``/api/2.0mlflow/experiments/search-datasets``, missing the slash). Every spelling is
    reachable, so binding only the expected one leaves the others returning data with no
    permission check. Enumerating the real routing table avoids having to predict them.
    """
    from mlflow.server import app as mlflow_flask_app

    for rule in mlflow_flask_app.url_map.iter_rules():
        path = str(rule)
        if path.endswith(suffix) and method in (rule.methods or set()):
            BEFORE_REQUEST_VALIDATORS[(path, method)] = validator


# Suffixes deliberately omit the leading slash: MLflow registers some of these as
# "/api/2.0mlflow/..." without it, and those spellings are reachable too.
for _suffix, _method, _validator in (
    ("mlflow/experiments/search-datasets", "POST", validate_can_search_datasets),
    ("mlflow/get-trace-artifact", "GET", validate_can_read_trace_artifact),
    ("mlflow/metrics/get-history-bulk", "GET", validate_can_read_metric_history_bulk),
    ("mlflow/metrics/get-history-bulk-interval", "GET", validate_can_read_metric_history_bulk_interval),
    ("mlflow/upload-artifact", "POST", validate_can_update_run_artifact),
    ("mlflow/runs/create-promptlab-run", "POST", validate_can_create_promptlab_run),
    ("mlflow/gateway-proxy", "GET", validate_gateway_proxy),
    ("mlflow/gateway-proxy", "POST", validate_gateway_proxy),
    # UI-started background jobs: a run is created in the experiment and the named traces
    # are read, so UPDATE on the experiment and READ on every trace's experiment.
    ("mlflow/issues/invoke", "POST", validate_can_invoke_issue_detection),
    ("mlflow/genai/evaluate/invoke", "POST", validate_can_invoke_genai_evaluate),
    # Recomputes an experiment's issue-detection schedule state and writes it back as experiment
    # tags (MLflow 3.18): UPDATE on the experiment.
    ("mlflow/issues/schedule/state", "POST", validate_can_sync_issue_detection_schedule),
    # Reading and cancelling those jobs goes through the job's experiment.
    ("mlflow/jobs/<job_id>", "GET", validate_can_read_job),
    ("mlflow/jobs/cancel/<job_id>", "PATCH", validate_can_cancel_job),
    # Online scoring configuration of a registered scorer.
    ("mlflow/scorers/online-config", "PUT", validate_can_update_online_scoring_config),
    ("mlflow/scorers/online-configs", "GET", validate_can_read_online_scoring_configs),
    # Tags of a registered scorer (MLflow 3.19).
    ("mlflow/scorers/update-tags", "POST", validate_can_update_scorer_tags),
    # Demo data generation creates and hard-deletes a shared experiment: admin-only.
    ("mlflow/demo/generate", "POST", _deny_non_admin),
    ("mlflow/demo/delete", "POST", _deny_non_admin),
):
    _bind_non_proto_route(_suffix, _method, _validator)


LOGGED_MODEL_BEFORE_REQUEST_HANDLERS = {
    # Records the model as an output of the source run it names, so that run needs UPDATE too.
    CreateLoggedModel: validate_can_create_logged_model,
    GetLoggedModel: validate_can_read_logged_model,
    # Lists the logged model's artifact tree: READ on its experiment (issue #289).
    ListLoggedModelArtifacts: validate_can_read_logged_model,
    DeleteLoggedModel: validate_can_delete_logged_model,
    FinalizeLoggedModel: validate_can_update_logged_model,
    DeleteLoggedModelTag: validate_can_delete_logged_model,
    SetLoggedModelTags: validate_can_update_logged_model,
    LogLoggedModelParamsRequest: validate_can_update_logged_model,
}


def get_logged_model_before_request_handler(request_class):
    return LOGGED_MODEL_BEFORE_REQUEST_HANDLERS.get(request_class)


def _re_compile_path(path: str) -> re.Pattern:
    """
    Convert a path with angle brackets to a regex pattern. For example,
    "/api/2.0/experiments/<experiment_id>" becomes "/api/2.0/experiments/([^/]+)".
    """
    return re.compile(re.sub(r"<([^>]+)>", r"([^/]+)", path))


# Routes whose path carries a parameter (e.g. /prompt-optimization/jobs/<job_id>) are keyed
# in BEFORE_REQUEST_VALIDATORS by the placeholder MLflow registers, which never equals a
# concrete request path. They therefore need regex matching, exactly as workspace and
# logged-model routes already do. Built after every update() above so none are missed.
PARAMETERIZED_BEFORE_REQUEST_VALIDATORS = {
    (_re_compile_path(path), method): validator for (path, method), validator in BEFORE_REQUEST_VALIDATORS.items() if "<" in path
}


LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS = {
    # Paths for logged models contains path parameters (e.g. /mlflow/logged-models/<model_id>)
    (_re_compile_path(http_path), method): handler
    for http_path, handler, methods in get_endpoints(get_logged_model_before_request_handler)
    for method in methods
}


# GET /ajax-api/2.0/mlflow/logged-models/<model_id>/artifacts/files serves a logged model's
# artifact CONTENT. MLflow registers it with a plain @app.route rather than a protobuf
# message, so get_endpoints() never yields it and the map above cannot cover it; it used
# to reach no check at all (issue #289). Derived from the real routing table so every
# prefix MLflow serves it under is bound.
LOGGED_MODEL_ARTIFACT_FILES_SUFFIX = "/mlflow/logged-models/<model_id>/artifacts/files"


def _logged_model_artifact_files_paths() -> list[str]:
    """Every Flask rule MLflow registers for the logged-model artifact download route."""
    from mlflow.server import app as mlflow_flask_app

    return sorted({str(rule) for rule in mlflow_flask_app.url_map.iter_rules() if str(rule).endswith(LOGGED_MODEL_ARTIFACT_FILES_SUFFIX)})


LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS.update(
    {(_re_compile_path(path), "GET"): validate_can_read_logged_model for path in _logged_model_artifact_files_paths()}
)

# Workspace RPC handlers (per decision WSAUTH-A: regex pattern matching like logged models)
WORKSPACE_BEFORE_REQUEST_HANDLERS = {
    CreateWorkspace: validate_can_create_workspace,
    GetWorkspace: validate_can_read_workspace,
    ListWorkspaces: validate_can_list_workspaces,
    UpdateWorkspace: validate_can_update_workspace,
    DeleteWorkspace: validate_can_delete_workspace,
}


def get_workspace_before_request_handler(request_class):
    return WORKSPACE_BEFORE_REQUEST_HANDLERS.get(request_class)


WORKSPACE_BEFORE_REQUEST_VALIDATORS = {
    (_re_compile_path(http_path), method): handler
    for http_path, handler, methods in get_endpoints(get_workspace_before_request_handler)
    for method in methods
    if handler is not None
}


# ---------------------------------------------------------------------------
# Workspace creation gating (per WSAUTH-F / WSAUTH-03)
# ---------------------------------------------------------------------------

_WORKSPACE_GATED_CREATION_PATHS: set[tuple[str, str]] | None = None


def _get_workspace_gated_creation_paths() -> set[tuple[str, str]]:
    """Lazily build the set of (path, method) pairs for workspace-gated creation."""
    global _WORKSPACE_GATED_CREATION_PATHS
    if _WORKSPACE_GATED_CREATION_PATHS is None:
        from mlflow.protos.service_pb2 import CreateExperiment
        from mlflow.protos.service_pb2 import CreateGatewayEndpoint
        from mlflow.protos.service_pb2 import CreateGatewayModelDefinition
        from mlflow.protos.service_pb2 import CreateGatewaySecret
        from mlflow.protos.model_registry_pb2 import CreateRegisteredModel

        paths = set()
        gated_creation_handlers = (CreateExperiment, CreateRegisteredModel, CreateGatewayEndpoint, CreateGatewaySecret, CreateGatewayModelDefinition)
        for http_path, handler, methods in get_endpoints(lambda rc: rc if rc in gated_creation_handlers else None):
            if handler in gated_creation_handlers:
                for method in methods:
                    paths.add((http_path, method))
        _WORKSPACE_GATED_CREATION_PATHS = paths
    return _WORKSPACE_GATED_CREATION_PATHS


_CREATE_GRANT_PATHS: set[tuple[str, str]] | None = None


def _get_create_grant_paths() -> set:
    """Paths whose after-request handler auto-grants the creator MANAGE (issue #262).

    Lazily derived from after_request's CREATOR_GRANT_REQUEST_CLASSES so the set stays in
    sync when create endpoints are added. Deferred import avoids any hook import cycle.
    """
    global _CREATE_GRANT_PATHS
    if _CREATE_GRANT_PATHS is None:
        from mlflow_oidc_auth.hooks.after_request import CREATOR_GRANT_REQUEST_CLASSES

        paths: set[tuple[str, str]] = set()
        for http_path, handler, methods in get_endpoints(lambda rc: rc if rc in CREATOR_GRANT_REQUEST_CLASSES else None):
            if handler in CREATOR_GRANT_REQUEST_CLASSES:
                for method in methods:
                    paths.add((http_path, method))
        _CREATE_GRANT_PATHS = paths
    return _CREATE_GRANT_PATHS


def _requires_existing_user(path: str, method: str) -> bool:
    """True for create endpoints that will grant the caller MANAGE post-commit."""
    return (path, method) in _get_create_grant_paths()


def _is_new_version_of_existing_scorer() -> bool:
    """True for a ``RegisterScorer`` that adds a version to a scorer MLflow already holds.

    Such a request grants nothing afterwards (only version 1 does), so it needs no
    permission record. Only consulted for a caller without one; any lookup failure
    answers False, keeping the guard.
    """
    from mlflow.server.handlers import _get_tracking_store

    from mlflow_oidc_auth.utils import get_request_param

    register_paths = {
        (path, method)
        for path, handler, methods in get_endpoints(lambda rc: rc if rc is RegisterScorer else None)
        if handler is RegisterScorer
        for method in methods
    }
    if (request.path, request.method) not in register_paths:
        return False
    try:
        _get_tracking_store().get_scorer(get_request_param("experiment_id"), get_request_param("name"))
    except Exception:
        return False  # not found, or unknown: treat as a creation and keep the guard
    return True


def _is_workspace_gated_creation(path: str, method: str) -> bool:
    """Check if a request path/method corresponds to a workspace-gated creation endpoint."""
    return (path, method) in _get_workspace_gated_creation_paths()


_ARTIFACT_PROXY_MARKER = "/mlflow-artifacts/"


def _build_artifact_proxy_prefixes() -> tuple[str, ...]:
    """Every prefix under which MLflow serves the artifact proxy.

    MLflow registers the artifact proxy under BOTH ``/api/2.0`` and ``/ajax-api/2.0``
    (the latter is what the web UI calls), across several route families —
    ``artifacts``, ``mpu/{create,complete,abort}`` and ``presigned``. Hardcoding one
    prefix left the other families reaching no authorization check at all, because an
    unmatched path falls through ``before_request_hook`` and is allowed (issue #283).

    Derived from MLflow's real routing table so a future release that adds another
    artifact route or prefix is covered automatically.
    """
    from mlflow.server import app as mlflow_flask_app

    prefixes = set()
    for rule in mlflow_flask_app.url_map.iter_rules():
        path = str(rule)
        index = path.find(_ARTIFACT_PROXY_MARKER)
        if index != -1:
            prefixes.add(path[: index + len(_ARTIFACT_PROXY_MARKER)])
    return tuple(sorted(prefixes))


_ARTIFACT_PROXY_PREFIXES: tuple[str, ...] = _build_artifact_proxy_prefixes()

if not _ARTIFACT_PROXY_PREFIXES:
    # A security control must not silently become a no-op: with no prefixes every
    # artifact request would skip authorization entirely.
    raise RuntimeError(
        "mlflow-oidc-auth: could not derive any artifact-proxy prefixes from MLflow's "
        "routing table, so artifact requests would be unauthorized. Refusing to start "
        "(issue #283)."
    )


def _artifact_proxy_family(path: str) -> Optional[str]:
    """Return the artifact route family ('artifacts' / 'mpu' / 'presigned'), or None."""
    for prefix in _ARTIFACT_PROXY_PREFIXES:
        if path.startswith(prefix):
            return path[len(prefix) :].split("/", 1)[0] or None
    return None


def _get_proxy_artifact_validator(method: str, view_args: Optional[Dict[str, Any]], path: Optional[str] = None) -> Optional[Callable[[str], bool]]:
    """Pick the validator for an artifact-proxy request by route family and method.

    ``path`` is optional only for backward compatibility with callers that predate the
    multi-family support; without it the ``artifacts`` family is assumed.
    """
    family = _artifact_proxy_family(path) if path is not None else "artifacts"

    # werkzeug registers HEAD alongside every GET rule and routes it to the same
    # handler, so it is a read. Without this it fell through to "no validator" and was
    # denied outright — even for a user holding MANAGE.
    method = authorization_method(method)

    if family == "mpu":
        # create / complete / abort all WRITE to the artifact path.
        return validate_can_update_experiment_artifact_proxy if method == "POST" else None

    if family == "presigned":
        # Issues a presigned DOWNLOAD url — a read of the underlying artifact.
        return validate_can_read_experiment_artifact_proxy if method == "GET" else None

    if family not in (None, "artifacts"):
        # An artifact family we do not know about. Return no validator so the caller
        # denies, rather than falling through and granting read (issue #283).
        return None

    return {
        # Covers both the download route and the argument-less list route; the list
        # route's experiment id comes from the `path` query parameter.
        "GET": validate_can_read_experiment_artifact_proxy,
        "PUT": validate_can_update_experiment_artifact_proxy,  # Upload
        "DELETE": validate_can_delete_experiment_artifact_proxy,  # Delete
    }.get(method)


def _is_proxy_artifact_path(path: str) -> bool:
    return path.startswith(_ARTIFACT_PROXY_PREFIXES)


def _find_validator(req: Request) -> Optional[Callable[[str], bool]]:
    """
    Finds the validator matching the request path and method.

    HEAD is folded onto GET (issue #286). werkzeug auto-registers HEAD on every GET
    rule and dispatches it to the same view, but every validator here is registered
    under "GET", so keying the lookup on the literal method left HEAD matching
    nothing. A None validator is not a deny — it falls through to the unvalidated
    path — so ``HEAD /get-artifact?path=<victim>`` sailed past the 403 its GET twin
    receives and returned the response headers, an existence and exact-size oracle
    over any tenant's data. The same fold is applied in
    ``dual_spelling_guard._is_proto_route``, ``_get_proxy_artifact_validator`` and
    ``after_request_hook``, all through the one shared ``authorization_method`` helper.
    """
    method = authorization_method(req.method)
    if "/mlflow/workspaces" in req.path:
        # Workspace routes use path parameters (e.g. /mlflow/workspaces/<workspace_name>)
        validator = next(
            (v for (pat, m), v in WORKSPACE_BEFORE_REQUEST_VALIDATORS.items() if pat.fullmatch(req.path) and m == method),
            None,
        )
        # Stash workspace name for after-request cascade delete (like gateway pattern)
        if validator is not None and method == "DELETE":
            from mlflow_oidc_auth.validators.workspace import (
                _extract_workspace_name_from_path,
            )

            ws_name = _extract_workspace_name_from_path()
            if ws_name:
                g._deleting_workspace_name = ws_name
        return validator
    if "/mlflow/logged-models" in req.path:
        # logged model routes are not registered in the app
        # so we need to check them manually
        return next(
            (v for (pat, m), v in LOGGED_MODEL_BEFORE_REQUEST_VALIDATORS.items() if pat.fullmatch(req.path) and m == method),
            None,
        )
    validator = BEFORE_REQUEST_VALIDATORS.get((req.path, method))
    if validator is not None:
        return validator
    # Fall back to the parameterized keys. Their paths carry a placeholder
    # ("/prompt-optimization/jobs/<job_id>") which never equals a concrete request path,
    # so the exact lookup above can never match them.
    return next(
        (v for (pat, m), v in PARAMETERIZED_BEFORE_REQUEST_VALIDATORS.items() if m == method and pat.fullmatch(req.path)),
        None,
    )


def before_request_hook():
    """Called before each request. If it did not return a response,
    the view function for the matched route is called and returns a response"""

    # MLflow mounts its routes under ``--static-prefix`` when it is set, so ``request.path``
    # carries the prefix on a prefixed deployment. Compare without it, as MLflow's own basic auth
    # does, or the server would require a session to answer its own health probe.
    if _is_unprotected_route(strip_static_prefix(request.path)):
        return None

    username, is_admin = _get_auth_context()
    if username is None:
        return responses.make_auth_required_response()
    # MLflow's handlers attribute review-queue ownership and review work to
    # g.mlflow_authenticated_user (a username string, read by MLflow 3.14 and later) and fall
    # back to client-supplied values when it is unset. No database access.
    if getattr(g, "mlflow_authenticated_user", None) is None:
        g.mlflow_authenticated_user = username

    logger.debug(f"Before request hook called for path: {request.path}, method: {request.method}, username: {username}, is admin: {is_admin}")
    validator = _find_validator(request)
    _stash_gateway_context(validator)
    # Issue #270: reject proto-JSON dual-spelling before any authorization decision.
    # A body that spells one field two ways (e.g. experiment_id + experimentId) is
    # ambiguous — protobuf silently keeps the last, letting a single-spelling authz
    # check be bypassed while MLflow acts on the other value. No legitimate client
    # sends both, so 400 is always safe. Runs before the admin early-out because the
    # request is malformed regardless of who sends it.
    collision = find_dual_spelling_collision(request)
    if collision is not None:
        logger.warning(f"Rejecting {request.method} {request.path}: field '{collision}' specified under multiple spellings")
        return responses.make_bad_request_response({"message": f"Ambiguous request: field '{collision}' was specified under multiple spellings"})
    # Issue #270: a GET with an empty query string makes MLflow proto-parse the JSON
    # body instead of the args. Validators that read request.args then authorize
    # vacuously — without any store lookup — while MLflow serves whatever the body
    # named. No legitimate client sends a GET body, so reject it.
    if has_unexpected_get_body(request):
        logger.warning(f"Rejecting {request.method} {request.path}: GET carries a request body that MLflow would parse")
        return responses.make_bad_request_response({"message": "Ambiguous request: GET parameters must be sent in the query string, not a request body"})
    # Issue #262: an authenticated user with no permission-DB record (e.g. API-first via a
    # bearer token, never logged in through the browser) would have MLflow commit the new
    # resource while the after-request MANAGE grant fails on the missing user, leaving an
    # ownerless resource invisible to everyone including its creator. Reject such creates
    # pre-commit. This runs before the admin early-out because an API-first admin hits the
    # identical failure. When bearer provisioning (OIDC_PROVISION_ON_BEARER_AUTH) is enabled,
    # the user is created in auth middleware before this runs, so has_user is already True.
    # A RegisterScorer that adds a version to an existing scorer grants nothing, so it is exempt.
    if _requires_existing_user(request.path, request.method) and not store.has_user(username) and not _is_new_version_of_existing_scorer():
        logger.warning(f"Denying {request.method} {request.path} for {username}: no permission record yet, cannot own the created resource (issue #262)")
        return responses.make_forbidden_response()
    if is_admin:
        # Admins skip validators, but a custom review queue may still not take a
        # registered username as its name (a data-integrity rule, as in MLflow's own auth
        # plugin). Non-admins meet the rule inside the validator, after the permission check.
        enforce_review_queue_name_not_username(validator)
        return None
    # Workspace creation gating (per WSAUTH-F / WSAUTH-03)
    if config.MLFLOW_ENABLE_WORKSPACES and _is_workspace_gated_creation(request.path, request.method):
        from mlflow.utils.workspace_utils import DEFAULT_WORKSPACE_NAME

        from mlflow_oidc_auth.bridge.user import get_authorization_workspace, get_request_workspace
        from mlflow_oidc_auth.utils.workspace_cache import (
            get_workspace_permission_cached,
        )

        # AuthMiddleware already normalized the header the way MLflow does, so an empty or
        # whitespace-only header arrives as None rather than "". The header alone decides
        # whether the request named its workspace; the workspace it creates in also covers a
        # header-less request that MLflow serves from MLFLOW_WORKSPACE (issue #482).
        named_workspace = get_request_workspace()
        workspace = get_authorization_workspace()
        # When no workspace context is supplied, MLflow resolves the request to the
        # default workspace, so the guards must treat it as such rather than skip.
        effective_workspace = workspace or DEFAULT_WORKSPACE_NAME

        if named_workspace is None and config.OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT:
            logger.warning(f"Denying {request.method} {request.path} for {username}: workspace context is required for creation")
            return responses.make_forbidden_response()
        if effective_workspace == DEFAULT_WORKSPACE_NAME and config.OIDC_WORKSPACE_DENY_DEFAULT_CREATION:
            logger.warning(f"Denying {request.method} {request.path} for {username}: creation in the '{DEFAULT_WORKSPACE_NAME}' workspace is disabled")
            return responses.make_forbidden_response()
        if workspace is not None:
            ws_perm = get_workspace_permission_cached(username, workspace)
            threshold = config.OIDC_WORKSPACE_CREATION_PERMISSION
            if not meets_workspace_creation_threshold(ws_perm, threshold):
                required = workspace_creation_requirement(threshold).name
                logger.warning(f"Denying {request.method} {request.path} for {username}: {required} required on workspace '{workspace}'")
                return responses.make_forbidden_response()
    # authorization
    if validator:
        if not validator(username):
            return responses.make_forbidden_response()
    elif _is_proxy_artifact_path(request.path):
        if request.method == "OPTIONS":
            # Flask answers OPTIONS itself (provide_automatic_options); it never reaches
            # an artifact handler and carries no data, so it must not be gated.
            return None
        validator = _get_proxy_artifact_validator(request.method, request.view_args, request.path)
        if validator is None:
            # An artifact route we do not recognise must not be served unchecked — that
            # is exactly how the mpu/presigned families went ungated (issue #283).
            logger.warning(f"Denying unrecognised artifact-proxy route {request.method} {request.path}")
            return responses.make_forbidden_response()
        if not validator(username):
            return responses.make_forbidden_response()
    elif not _served_without_validator(request):
        # AGENTS rule 6: a route MLflow serves with no validator, no response filter and no
        # entry on the open list is refused to non-admins rather than served unchecked.
        logger.warning(f"Denying {request.method} {request.path} for {username}: route has no authorization rule")
        return responses.make_forbidden_response()
    return None


before_request_hook = catch_mlflow_exception(before_request_hook)


def _served_without_validator(req: Request) -> bool:
    """True if a non-admin may reach this route although no validator matched it.

    That is the case when Flask will not dispatch to a view at all (no matching rule: 404
    or 405; or an OPTIONS Flask answers itself), when the route is on the open list in
    ``route_policy``, when ``after_request`` filters its response, or when it sits under an
    unprotected prefix once MLflow's static prefix is removed. Everything else is refused.
    """
    rule = req.url_rule
    if rule is None:
        return True
    if req.method == "OPTIONS" and rule.provide_automatic_options:
        return True
    rule_path = str(rule.rule)
    method = authorization_method(req.method)
    return is_legitimately_open(rule_path, method) or is_filtered_in_after_request(rule_path, method) or _is_unprotected_route(strip_static_prefix(rule_path))


def _stash_gateway_context(validator) -> None:
    """Resolve and stash gateway resource names for after-request handlers.

    This must run for ALL users (including admins) because after-request
    handlers need the old resource name to propagate permission changes
    (renames) or clean up permission records (deletes).  The before-request
    validators run only for non-admin users and therefore cannot be relied
    upon for stashing.

    The tracking store still has the old name/state at before-request time,
    so ID-based resolution works correctly here.
    """
    if validator is None:
        return

    from mlflow_oidc_auth.validators.gateway import (
        _resolve_endpoint_name_from_id,
        _resolve_secret_name_from_id,
        _resolve_model_definition_name_from_id,
        _safe_param,
    )

    # --- Gateway endpoint: update (rename) or delete ---
    if validator in (
        validate_can_update_gateway_endpoint,
        validate_can_update_gateway_endpoint_config,
        validate_can_delete_gateway_endpoint,
    ):
        # The id MLflow itself reads, so the stashed name is the endpoint MLflow updates.
        endpoint_id = _safe_param("endpoint_id")
        if endpoint_id:
            name = _resolve_endpoint_name_from_id(endpoint_id)
            if name:
                if validator is not validate_can_delete_gateway_endpoint:
                    g._updating_gateway_endpoint_old_name = name
                    # The rows to move are fixed now: once MLflow releases the name, a new
                    # endpoint may take it, and its creator's grant must not move.
                    g._updating_gateway_endpoint_permission_ids = store.gateway_endpoint_permission_ids(name)
                else:
                    g._deleting_gateway_endpoint_name = name
        return

    # --- Gateway secret: delete ---
    if validator is validate_can_delete_gateway_secret:
        # DeleteGatewaySecret carries only secret_id: resolve the name of the secret MLflow deletes.
        secret_id = _safe_param("secret_id")
        secret_name = _resolve_secret_name_from_id(secret_id) if secret_id else None
        if secret_name:
            g._deleting_gateway_secret_name = secret_name
        return

    # --- Gateway model definition: update (rename) ---
    if validator is validate_can_update_gateway_model_definition:
        # The id MLflow itself reads, so the stashed name is the model definition MLflow updates.
        model_definition_id = _safe_param("model_definition_id")
        if model_definition_id:
            name = _resolve_model_definition_name_from_id(model_definition_id)
            if name:
                g._updating_gateway_model_definition_old_name = name
                g._updating_gateway_model_definition_permission_ids = store.gateway_model_definition_permission_ids(name)
        return

    # --- Gateway model definition: delete ---
    if validator is validate_can_delete_gateway_model_definition:
        # DeleteGatewayModelDefinition carries only model_definition_id: resolve the name of the
        # model definition MLflow deletes.
        model_definition_id = _safe_param("model_definition_id")
        name = _resolve_model_definition_name_from_id(model_definition_id) if model_definition_id else None
        if name:
            g._deleting_gateway_model_definition_name = name
        return


def find_dead_validator_paths() -> list:
    """Return validator paths that match no route MLflow actually registers.

    A validator keyed on a path MLflow does not serve is silently dead: ``_find_validator``
    matches the exact path, so the real endpoint falls through the hook unguarded instead of
    failing loudly. That is how ``/mlflow/scorer/invoke`` and four gateway routes ended up
    reachable without a permission check. Covered by a regression test rather than a startup
    assertion so that importing this module stays side-effect free.

    Static-prefix routes (``/get-artifact``) and the artifact proxy are excluded: they are
    matched by prefix rather than registered as exact rules.

    A path is dead in either of two ways: MLflow does not register it at all, or it carries a
    parameter placeholder that the exact-path lookup in ``_find_validator`` can never match.
    Checking only the first is a false negative — the prompt-optimization job routes were
    registered *and* unreachable, so a registration-only check reported them healthy.
    """
    from mlflow.server import app as mlflow_flask_app

    registered = {str(rule) for rule in mlflow_flask_app.url_map.iter_rules()}
    reachable_by_regex = {pattern.pattern for pattern, _method in PARAMETERIZED_BEFORE_REQUEST_VALIDATORS}

    dead = set()
    for path, _method in BEFORE_REQUEST_VALIDATORS:
        if not path.startswith(("/api/", "/ajax-api/")):
            continue
        if path not in registered:
            dead.add(path)
        elif "<" in path and _re_compile_path(path).pattern not in reachable_by_regex:
            dead.add(path)
    return sorted(dead)
