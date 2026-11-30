from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.security import (
    get_current_user,
    require_admin,
    require_billing_operator,
    require_owner,
)
from app.db.session import get_db
from app.infrastructure.ai.ollama_provider import OllamaProvider
from app.interfaces.ai.llm_provider import LLMProvider
from app.models.employment import Employment
from app.repositories.organization_repository import OrganizationRepository
from app.services.activity_service import ActivityService
from app.services.address_service import AddressService
from app.services.ai.assistant_service import AssistantService
from app.services.ai.tools.dispatcher import ToolDispatcher
from app.services.ai.tools.handlers.search_workers import SearchWorkersHandler
from app.services.ai.tools.registry import (
    ToolRegistry,
    create_search_workers_tool,
)
from app.services.assignment_service import AssignmentService
from app.services.ai.tools.catalog import create_read_only_tools
from app.services.ai.tools.handlers.directory import WorkerDetailsHandler, SearchClientsHandler, ClientDetailsHandler
from app.services.ai.tools.handlers.scheduling import SearchShiftsHandler, AggregateShiftsHandler, VisitDocumentationHandler
from app.services.ai.tools.handlers.care import (SearchAssignmentsHandler, ClientCareNeedHandler,
    CoverageGapsHandler, SearchCareRequestsHandler, CareRequestDetailsHandler)
from app.services.ai.tools.handlers.operations import (WorkerAvailabilityHandler, AvailableWorkersHandler,
    SearchLeaveHandler, WorkerDocumentsHandler, VisitNoteHandler, SearchActivityHandler,
    AgencyAttentionHandler, BillingSummaryHandler)
from app.services.visit_query_service import VisitQueryService
from app.services.attention_service import AttentionService
from app.services.billing_adjustment_service import BillingAdjustmentService
from app.services.billing_onboarding_service import BillingOnboardingService
from app.services.billing_operator_service import BillingOperatorService
from app.services.billing_plan_service import BillingPlanService
from app.services.billing_profile_service import BillingProfileService
from app.services.billing_review_service import BillingReviewService
from app.services.billing_service import BillingService
from app.services.billing_upcoming_service import BillingUpcomingService
from app.services.billing_usage_service import BillingUsageService
from app.services.client_service import ClientService
from app.services.credential_service import CredentialService
from app.services.founding_offer_service import FoundingOfferService
from app.services.invitation_service import InvitationService
from app.services.leave_service import LeaveService
from app.services.notification_service import NotificationService
from app.services.org_member_service import OrgMemberService
from app.services.org_service import OrgService
from app.services.overtime_service import OvertimeService
from app.services.placement_service import PlacementService
from app.services.progress_note_service import ProgressNoteService
from app.services.push_device_service import PushDeviceService
from app.services.shift_service import ShiftService
from app.services.trial_activation_service import TrialActivationService
from app.services.weekly_care_need_service import WeeklyCareNeedService
from app.services.worker_account_service import WorkerAccountService
from app.services.worker_availability_service import WorkerAvailabilityService
from app.services.worker_client_service import WorkerClientService
from app.services.worker_note_service import WorkerNoteService
from app.services.worker_profile_service import WorkerProfileService


# Employment lookup


def get_active_employment_or_404(db: Session, current_user) -> Employment:
    employment = OrganizationRepository(db).get_active_employment_for_user(current_user.id)
    if not employment:
        raise AppError(status_code=404, code="NOT_FOUND", message="Member record not found")
    return employment


# Organization and staff


def get_org_user_service(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrgService:
    # User is authenticated but not yet an org member — no org_id to resolve
    return OrgService(db, current_user)


def get_org_admin_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> OrgService:
    return OrgService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


def get_org_owner_service(
    current_user=Depends(require_owner),
    db: Session = Depends(get_db),
) -> OrgService:
    return OrgService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


def get_org_member_admin_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> OrgMemberService:
    return OrgMemberService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


def get_org_org_member_service(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrgMemberService:
    return OrgMemberService(db, current_user)


def get_worker_availability_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> WorkerAvailabilityService:
    return WorkerAvailabilityService(db, current_user)


def get_invitation_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> InvitationService:
    return InvitationService(db, current_user)


def get_leave_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> LeaveService:
    return LeaveService(db, current_user)


def get_credential_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> CredentialService:
    return CredentialService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


# Clients and care


def get_client_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> ClientService:
    return ClientService(db, current_user)


def get_address_service(current_user=Depends(require_admin)) -> AddressService:
    return AddressService(current_user)


def get_weekly_care_need_service(
    current_user=Depends(require_admin), db: Session = Depends(get_db)
):
    return WeeklyCareNeedService(db, current_user)


def get_assignment_service(db: Session = Depends(get_db), current_user=Depends(require_admin)):
    member = get_active_employment_or_404(db, current_user)
    return AssignmentService(db, current_user, member.org_id)


def get_placement_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> PlacementService:
    employment = get_active_employment_or_404(db, current_user)
    return PlacementService(db, current_user, org_id=employment.org_id)


def get_placement_worker_service(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlacementService:
    employment = get_active_employment_or_404(db, current_user)
    return PlacementService(db, current_user, org_id=employment.org_id)


def get_progress_note_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> ProgressNoteService:
    return ProgressNoteService(db, current_user)


# Scheduling


def get_shift_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> ShiftService:

    return ShiftService(db, current_user)


def get_overtime_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return OvertimeService(db, current_user)


def get_worker_shift_service(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ShiftService:
    return ShiftService(db, current_user)


# Worker portal and notifications


def get_worker_account_service(
    current_user=Depends(get_current_user), db: Session = Depends(get_db),
) -> WorkerAccountService:
    return WorkerAccountService(db, current_user)


def get_worker_profile_service(
    current_user=Depends(get_current_user), db: Session = Depends(get_db),
) -> WorkerProfileService:
    return WorkerProfileService(db, current_user)


def get_worker_client_service(
    db: Session = Depends(get_db), current_user=Depends(get_current_user),
) -> WorkerClientService:
    return WorkerClientService(db, current_user)


def get_worker_note_service(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    return WorkerNoteService(db, current_user)


def get_notification_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> NotificationService:
    employment = get_active_employment_or_404(db, current_user)
    return NotificationService(db, current_user_id=employment.id)


def get_push_device_service(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    return PushDeviceService(db, current_user)


def get_push_device_cleanup_service(db: Session = Depends(get_db)):
    return PushDeviceService(db)


def get_attention_service(db: Session = Depends(get_db), current_user=Depends(require_admin)):
    return AttentionService(db, current_user)


def get_activity_service(db: Session = Depends(get_db), current_user=Depends(require_admin)):
    return ActivityService(db, current_user)


# AI assistant


def get_llm_provider() -> LLMProvider:
    return OllamaProvider(settings.ollama_base_url, settings.ollama_model,
                          settings.ollama_timeout_seconds)


def get_assistant_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
    provider: LLMProvider = Depends(get_llm_provider),
    shift_service: ShiftService = Depends(get_shift_service),
    org_member_service: OrgMemberService = Depends(get_org_member_admin_service),
    client_service: ClientService = Depends(get_client_service),
    assignment_service: AssignmentService = Depends(get_assignment_service),
    care_need_service: WeeklyCareNeedService = Depends(get_weekly_care_need_service),
    placement_service: PlacementService = Depends(get_placement_service),
    availability_service: WorkerAvailabilityService = Depends(get_worker_availability_service),
    leave_service: LeaveService = Depends(get_leave_service),
    credential_service: CredentialService = Depends(get_credential_service),
    note_service: ProgressNoteService = Depends(get_progress_note_service),
    activity_service: ActivityService = Depends(get_activity_service),
    attention_service: AttentionService = Depends(get_attention_service),
) -> AssistantService:
    # FastAPI supplies the admin identity and authorized application services. Its dependency
    # cache shares get_db's session across these dependencies within this request.
    # Assemble tools here so the assistant receives its dependencies ready to use.
    # Each handler shares this request's authorized service and database session.
    search_workers_handler = SearchWorkersHandler(org_member_service)
    search_workers_tool = create_search_workers_tool(search_workers_handler)
    visit_queries = VisitQueryService(shift_service)
    billing_service = BillingService(db, current_user, org_id=shift_service.org_id)
    # Extend the catalog here, not with tool-specific branches in AssistantService.
    # All services are scoped to this authenticated request and share its session.
    definitions = create_read_only_tools(
        worker_details=WorkerDetailsHandler(org_member_service),
        clients=SearchClientsHandler(client_service), client_details=ClientDetailsHandler(client_service),
        shifts=SearchShiftsHandler(visit_queries), aggregates=AggregateShiftsHandler(visit_queries),
        assignments=SearchAssignmentsHandler(assignment_service), care_need=ClientCareNeedHandler(care_need_service),
        coverage=CoverageGapsHandler(care_need_service), availability=WorkerAvailabilityHandler(availability_service),
        available_workers=AvailableWorkersHandler(availability_service), leave=SearchLeaveHandler(leave_service),
        documents=WorkerDocumentsHandler(credential_service), care_requests=SearchCareRequestsHandler(placement_service),
        care_request_details=CareRequestDetailsHandler(placement_service),
        documentation=VisitDocumentationHandler(visit_queries), note=VisitNoteHandler(note_service),
        activity=SearchActivityHandler(activity_service), attention=AgencyAttentionHandler(attention_service),
        billing=BillingSummaryHandler(billing_service),
    )
    tool_registry = ToolRegistry([search_workers_tool, *definitions])
    # Advertising and execution share the same request-scoped approved tools.
    tool_dispatcher = ToolDispatcher(tool_registry)
    return AssistantService(
        db, current_user, provider,
        tool_registry=tool_registry, tool_dispatcher=tool_dispatcher,
    )


# Billing


def get_billing_review_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return BillingReviewService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_operator_review_service(current_user=Depends(require_billing_operator), db: Session = Depends(get_db)):
    return BillingReviewService(db, current_user)


def get_billing_plan_service(current_user=Depends(require_owner), db: Session = Depends(get_db)):
    return BillingPlanService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_billing_profile_service(current_user=Depends(require_owner), db: Session = Depends(get_db)):
    return BillingProfileService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_billing_operator_service(current_user=Depends(require_billing_operator), db: Session = Depends(get_db)):
    return BillingOperatorService(db, current_user)


def get_billing_upcoming_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return BillingUpcomingService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_billing_usage_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return BillingUsageService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_owner_billing_usage_service(current_user=Depends(require_owner), db: Session = Depends(get_db)):
    return BillingUsageService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_billing_adjustment_operator_service(current_user=Depends(require_billing_operator), db: Session = Depends(get_db)):
    return BillingAdjustmentService(db, current_user)


def get_billing_adjustment_admin_service(current_user=Depends(require_admin), db: Session = Depends(get_db)):
    return BillingAdjustmentService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_founding_offer_service(
    current_user=Depends(require_billing_operator),
    db: Session = Depends(get_db),
) -> FoundingOfferService:
    return FoundingOfferService(db, current_user)


def get_billing_onboarding_service(
    current_user=Depends(require_owner),
    db: Session = Depends(get_db),
) -> BillingOnboardingService:
    return BillingOnboardingService(db, current_user, OrgService.get_user_org_id(current_user, db))


def get_trial_activation_service(
    current_user=Depends(require_billing_operator),
    db: Session = Depends(get_db),
) -> TrialActivationService:
    return TrialActivationService(db, current_user)


def get_billing_service(
    current_user=Depends(require_admin),
    db: Session = Depends(get_db),
) -> BillingService:
    return BillingService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


def get_owner_billing_service(
    current_user=Depends(require_owner),
    db: Session = Depends(get_db),
) -> BillingService:
    return BillingService(db, current_user, org_id=OrgService.get_user_org_id(current_user, db))


def get_billing_webhook_service(
    db: Session = Depends(get_db),
) -> BillingService:
    # No auth — Stripe signature is verified inside handle_webhook
    return BillingService(db)
