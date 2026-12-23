"""Request bodies and the fixed value lists the API accepts."""

import enum
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class DocType(str, enum.Enum):
    """Document categories the API accepts. Add a value here to allow a new one."""

    PHOTO_VERIFICATION = "photo_verification"
    CHILD_PHOTO = "child_photo"
    APPLICATION_FORM = "application_form"
    ACCOUNT_BOOK = "account_book"
    EDUCATION_INFO = "education_info"


class TaskType(str, enum.Enum):
    DOCUMENT_INTAKE = "document_intake"
    PHOTO_VERIFICATION = "photo_verification"


class IntakeMethod(str, enum.Enum):
    FOLDER = "folder"
    SCANNER = "scanner"
    USB_SD = "usb_sd"

class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    """What the desktop's SessionInfo is built from; tests/test_api_contract.py keeps the two in step."""

    session_token: str
    user_id: str
    username: str
    full_name: str
    role: str
    assigned_cluster: Optional[str] = None
    must_change_password: bool = False


class CreateBatchRequest(BaseModel):
    area_code: str
    task_type: TaskType
    reporting_year: int
    intake_method: IntakeMethod


class ConfirmBatchRequest(BaseModel):
    acknowledge_issues: bool = False


class DistributeBatchRequest(BaseModel):
    employee_user_id: str


class MatchUnmatchedRequest(BaseModel):
    child_id: str
    doc_type: DocType = DocType.PHOTO_VERIFICATION


class ConfirmDocumentRequest(BaseModel):
    # Optional correction: confirm the document for a different child of the same region.
    child_id: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateUserRequest(BaseModel):
    username: str
    full_name: str
    role: str
    assigned_cluster: Optional[str] = None
    temporary_password: str


class ResetPasswordRequest(BaseModel):
    temporary_password: str


class SetActiveRequest(BaseModel):
    is_active: bool


class ChangeRoleRequest(BaseModel):
    role: str
    assigned_cluster: Optional[str] = None


class BackupFolderRequest(BaseModel):
    # Kept as one line of .env, so nothing that would be read there as a quote, comment or new line.
    folder: str = Field(min_length=2, max_length=300, pattern=r"^[^\x00-\x1f\"'`#$]+$")


class CreateAreaRequest(BaseModel):
    area_code: str = Field(pattern=r"^[A-Za-z]{2,4}$")  # same rule as child IDs and the Excel import
    macro_region: str = Field(min_length=1, max_length=50)
    zone: Optional[str] = Field(default=None, max_length=100)
    woreda: Optional[str] = Field(default=None, max_length=100)

class FinishChildRequest(BaseModel):
    outcome: str
    failure_reason: Optional[str] = None


class TransferChildRequest(BaseModel):
    to_area_code: str
    reason: str


class ChildYearStateRequest(BaseModel):
    to_state: Literal["imported", "documents_received", "verified", "failed"]
    note: str = ""


class AnnualRecordFields(BaseModel):
    """Fields a user may set on a child's yearly record; anything left out is not changed."""
    child_age: Optional[int] = None
    health_status: Optional[str] = None
    education_level: Optional[str] = None
    school_name: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    guardian_name: Optional[str] = None
    means_of_income: Optional[str] = None
    collector_name: Optional[str] = None
    remarks: Optional[str] = None


class VerificationOutcome(str, enum.Enum):
    """The four results a verifier can record (audit T3-2). Only MATCH passes."""

    MATCH = "match"
    MISMATCH = "mismatch"  # not the same child
    UNCLEAR = "unclear_photo"  # can't tell: blurred, dark, face hidden
    WRONG_DOCUMENT = "wrong_document"  # not a photo of a child, or another child's file


class VerifyRequest(BaseModel):
    outcome: VerificationOutcome
    photo_id: str  # doc_id of the photo the verifier looked at; 409 if a newer one came in since
    note: str = ""


class BankProposal(BaseModel):
    holder: str = Field(min_length=1, max_length=150)
    number: str = Field(min_length=1, max_length=40)
    branch: str = Field(default="", max_length=100)


class BankCheck(BaseModel):
    approve: bool
    proposed_at: datetime  # the proposal on the checker's screen; 409 if it has changed since
    number: str = ""  # to approve, the checker types the full number from the bank book
    note: str = ""


class BankReveal(BaseModel):
    reason: str = Field(min_length=5, max_length=300)
