from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


# --- Auth ---
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str = "admin"
    allowed_group: str | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=6, max_length=128)


class PanelUserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    role: Literal["admin", "reseller"] = "reseller"
    allowed_group: str | None = Field(default=None, max_length=64)
    allowed_inbound_ids: list[int] = Field(default_factory=list)
    can_create_clients: bool = True
    can_renew_clients: bool = True
    can_change_plan: bool = True
    can_delete_transactions: bool = False
    is_active: bool = True


class PanelUserUpdate(BaseModel):
    password: str | None = Field(default=None, min_length=6, max_length=128)
    role: Literal["admin", "reseller"] | None = None
    allowed_group: str | None = Field(default=None, max_length=64)
    allowed_inbound_ids: list[int] | None = None
    can_create_clients: bool | None = None
    can_renew_clients: bool | None = None
    can_change_plan: bool | None = None
    can_delete_transactions: bool | None = None
    is_active: bool | None = None


class PanelUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: str
    allowed_group: str | None
    allowed_inbound_ids: list[int] = Field(default_factory=list)
    can_create_clients: bool
    can_renew_clients: bool
    can_change_plan: bool
    can_delete_transactions: bool
    is_active: bool
    created_at: datetime


# --- Groups ---
class GroupRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    match_type: Literal["prefix", "suffix", "regex"] = "prefix"
    pattern: str = Field(min_length=1, max_length=128)
    priority: int = Field(default=100, ge=1, le=9999)
    is_free: bool = False
    notes: str = ""


class GroupRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    match_type: Literal["prefix", "suffix", "regex"] | None = None
    pattern: str | None = Field(default=None, min_length=1, max_length=128)
    priority: int | None = Field(default=None, ge=1, le=9999)
    is_free: bool | None = None
    notes: str | None = None


class GroupRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    match_type: str
    pattern: str
    priority: int
    is_free: bool
    notes: str
    created_at: datetime


# --- Plans ---
class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    duration_days: int = Field(ge=0, le=3650)
    traffic_gb: float = Field(ge=0)
    price: float = Field(ge=0)
    currency: str = "تومان"
    group_id: int | None = None
    reset_traffic_on_renew: bool = True
    tolerance_days: int = Field(default=2, ge=0, le=30)
    tolerance_gb: float = Field(default=1.0, ge=0, le=100)
    is_active: bool = True


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    duration_days: int | None = Field(default=None, ge=0, le=3650)
    traffic_gb: float | None = Field(default=None, ge=0)
    price: float | None = Field(default=None, ge=0)
    currency: str | None = None
    group_id: int | None = None
    reset_traffic_on_renew: bool | None = None
    tolerance_days: int | None = Field(default=None, ge=0, le=30)
    tolerance_gb: float | None = Field(default=None, ge=0, le=100)
    is_active: bool | None = None


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    duration_days: int
    traffic_gb: float
    price: float
    currency: str
    group_id: int | None
    group_name: str | None = None
    reset_traffic_on_renew: bool
    tolerance_days: int
    tolerance_gb: float
    is_active: bool
    created_at: datetime


# --- Clients & Renew ---
class ClientOut(BaseModel):
    client_uuid: str
    inbound_id: int
    inbound_remark: str
    inbounds: list[str] = []
    inbound_count: int = 1
    email: str
    group_name: str
    expiry_time_ms: int
    days_remaining: float | None
    total_gb: float
    used_gb: float
    remaining_gb: float | None
    enable: bool
    is_expired: bool
    is_depleted: bool
    comment: str
    last_synced_at: datetime


class RenewClientRequest(BaseModel):
    plan_id: int | None = None
    custom_days: int | None = Field(default=None, ge=0, le=3650)
    custom_traffic_gb: float | None = Field(default=None, ge=0)
    custom_price: float | None = Field(default=None, ge=0)
    reset_traffic: bool = True
    extend_from_existing: bool = True
    payment_status: Literal["paid", "unpaid", "free"] = "paid"
    auto_disable_if_unpaid: bool = False
    auto_disable_days: int = Field(default=7, ge=1, le=90)
    note: str = ""


# --- Transactions & Settlements ---
class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_uuid: str
    inbound_id: int
    email: str
    group_name: str
    plan_id: int | None
    plan_name: str
    source: str
    event_type: str
    delta_days: float
    delta_gb: float
    target_total_gb: float
    amount: float
    currency: str
    payment_status: str
    review_status: str
    note: str
    auto_disable_if_unpaid: bool = False
    auto_disable_at: datetime | None = None
    auto_disabled_at: datetime | None = None
    created_at: datetime
    approved_at: datetime | None


class ApproveTransactionRequest(BaseModel):
    plan_id: int | None = None
    amount: float | None = Field(default=None, ge=0)
    payment_status: Literal["paid", "unpaid", "free"] = "paid"
    note: str | None = None


class RejectTransactionRequest(BaseModel):
    note: str = "رد شده / رایگان"


class UpdatePaymentStatusRequest(BaseModel):
    payment_status: Literal["paid", "unpaid", "free"]


class ChangeTransactionPlanRequest(BaseModel):
    plan_id: int | None = None
    custom_days: int | None = Field(default=None, ge=0, le=3650)
    custom_traffic_gb: float | None = Field(default=None, ge=0)
    custom_price: float | None = Field(default=None, ge=0)
    apply_to_xui: bool = True
    reset_traffic: bool = False
    payment_status: Literal["paid", "unpaid", "free"] | None = None
    note: str | None = None


class ManualTransactionCreate(BaseModel):
    email: str = Field(min_length=1, max_length=192)
    group_name: str = Field(default="Ungrouped", max_length=64)
    plan_id: int | None = None
    event_type: Literal["new_client", "renewal", "traffic_reset", "topup"] = "renewal"
    delta_days: float = 30.0
    delta_gb: float = 0.0
    amount: float = Field(ge=0)
    currency: str = "تومان"
    payment_status: Literal["paid", "unpaid", "free"] = "paid"
    note: str = ""


class SettlementCreate(BaseModel):
    group_name: str = Field(min_length=1, max_length=64)
    amount: float = Field(gt=0)
    currency: str = "تومان"
    note: str = ""


class SettlementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_name: str
    amount: float
    currency: str
    note: str
    settled_at: datetime


class GroupDebtSummaryOut(BaseModel):
    group_name: str
    unpaid_count: int
    unpaid_amount: float
    paid_count: int
    paid_amount: float
    settled_amount: float
    net_debt: float
    currency: str


# --- Sync ---
class SyncLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    started_at: datetime
    finished_at: datetime | None
    status: str
    clients_scanned: int
    events_detected: int
    pending_created: int
    error_message: str


class InboundOut(BaseModel):
    id: int
    remark: str
    protocol: str = ""
    port: int = 0
    enable: bool = True


class CreateClientRequest(BaseModel):
    email: str = Field(min_length=1, max_length=192)
    inbound_ids: list[int] = Field(min_length=1)
    plan_id: int | None = None
    custom_days: int | None = Field(default=None, ge=0, le=3650)
    custom_traffic_gb: float | None = Field(default=None, ge=0)
    custom_price: float | None = Field(default=None, ge=0)
    start_after_first_use: bool = False
    limit_ip: int = Field(default=0, ge=0)
    hwid_limit: int = Field(default=0, ge=0)
    reset_days: int = Field(default=0, ge=0)
    group_name: str = ""
    comment: str = ""
    tg_id: str = ""
    enable: bool = True
    # Optional manual credentials (auto-generated by 3x-ui if omitted)
    uuid: str = ""
    password: str = ""
    sub_id: str = ""
    hysteria_auth: str = ""
    payment_status: Literal["paid", "unpaid", "free"] = "unpaid"
    auto_disable_if_unpaid: bool = False
    auto_disable_days: int = Field(default=7, ge=1, le=90)
    note: str = ""


class ClientShareOut(BaseModel):
    email: str
    group_name: str
    sub_id: str
    sub_url: str
    sub_base_url: str
    has_sub_url: bool


class SyncSettingsUpdate(BaseModel):
    sync_enabled: bool | None = None
    sync_interval_seconds: int | None = Field(default=None, ge=30, le=3600)
    xui_sub_base_url: str | None = None
