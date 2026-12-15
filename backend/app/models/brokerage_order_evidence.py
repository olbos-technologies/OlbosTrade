"""Inert synthetic order and reconciliation evidence. No operational readers/writers."""
from sqlalchemy import (Table, Column, String, Integer, BigInteger, DateTime, Numeric, LargeBinary, Boolean, ForeignKey, ForeignKeyConstraint, UniqueConstraint, CheckConstraint, Index, text)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from app.core.database import Base
from app.models import brokerage_financial_ledger, oms_order
metadata=Base.metadata
def uid(n="id", **kw):
    return Column(n, UUID(as_uuid=True), **kw)

def scope():
    return [uid("organization_id",nullable=False),uid("brokerage_account_id",nullable=False)]

def fk(table,col,name):
    return ForeignKeyConstraint(["organization_id","brokerage_account_id",col],
        [table+".organization_id",table+".brokerage_account_id",table+".id"],name=name,ondelete="RESTRICT")

def common(p):
    return [ForeignKeyConstraint(["organization_id","brokerage_account_id"],["brokerage_accounts.organization_id","brokerage_accounts.id"],name="fk_"+p+"_account",ondelete="RESTRICT"),
        UniqueConstraint("organization_id","brokerage_account_id","id",name="uq_"+p+"_scope")]

def ck(p,n,expr):
    return CheckConstraint(expr,name="ck_"+p+"_"+n)

def ts(n,nullable=False):
    return Column(n,DateTime(timezone=True),nullable=nullable)

def lock(n):
    return Column(n,Boolean,nullable=False,server_default=text("false"))

def number(n):
    return f"({n} > -1e24 AND {n} < 1e24 AND scale({n}) <= 12)"

sessions=Table("brokerage_session_generations",metadata,uid(primary_key=True),*scope(),
    uid("evidence_batch_id",nullable=False),ts("first_observed_at"),ts("recorded_at"),
    lock("verified"),
    *common("bsg"),fk("brokerage_evidence_batches","evidence_batch_id","fk_bsg_batch"),
    ck("bsg","locked","verified=false"),
    ck("bsg","time","isfinite(first_observed_at) AND isfinite(recorded_at) AND first_observed_at<=recorded_at"))

identities=Table("brokerage_order_identities",metadata,uid(primary_key=True),*scope(),
    uid("evidence_batch_id",nullable=False),Column("provider_permanent_order_id",BigInteger,nullable=False),
    ts("first_observed_at"),ts("recorded_at"),Column("identity_sha256",LargeBinary,nullable=False),
    *common("boi"),fk("brokerage_evidence_batches","evidence_batch_id","fk_boi_batch"),
    UniqueConstraint("brokerage_account_id","provider_permanent_order_id",name="uq_boi_permanent"),
    ck("boi","shape","provider_permanent_order_id>0 AND octet_length(identity_sha256)=32"),
    ck("boi","time","isfinite(first_observed_at) AND isfinite(recorded_at) AND first_observed_at<=recorded_at"))

aliases=Table("brokerage_session_order_aliases",metadata,uid(primary_key=True),*scope(),
    uid("session_generation_id",nullable=False),uid("order_identity_id",nullable=False),
    uid("evidence_batch_id",nullable=False),Column("broker_client_id",BigInteger,nullable=False),
    Column("broker_session_order_id",BigInteger,nullable=False),
    ts("first_observed_at"),ts("recorded_at"),lock("verified"),
    *common("bsa"),fk("brokerage_evidence_batches","evidence_batch_id","fk_bsa_batch"),
    fk("brokerage_session_generations","session_generation_id","fk_bsa_session"),
    fk("brokerage_order_identities","order_identity_id","fk_bsa_identity"),
    UniqueConstraint("organization_id","brokerage_account_id","session_generation_id",
        "broker_client_id","broker_session_order_id",name="uq_bsa_alias"),
    UniqueConstraint("organization_id","brokerage_account_id","session_generation_id",
        "broker_client_id","broker_session_order_id","order_identity_id",name="uq_bsa_binding"),
    ck("bsa","locked","verified=false"),
    ck("bsa","client","broker_client_id>=0"),
    ck("bsa","time","isfinite(first_observed_at) AND isfinite(recorded_at) AND first_observed_at<=recorded_at"))

# A capture is a typed header in the observation table. Each state is a child
# of a capture; legs and claims are children of states. One-way seals only.
observations=Table("brokerage_order_observations",metadata,uid(primary_key=True),*scope(),
    uid("evidence_batch_id",nullable=False),uid("order_identity_id"),uid("parent_observation_id"),
    Column("record_kind",String(24),nullable=False),uid("session_generation_id",nullable=False),
    Column("broker_client_id",BigInteger),Column("broker_session_order_id",BigInteger),
    Column("broker_status",String(40)),Column("order_type",String(32)),Column("side",String(8)),
    Column("time_in_force",String(16)),Column("total_quantity",Numeric),Column("filled_quantity",Numeric),
    Column("remaining_quantity",Numeric),Column("limit_price",Numeric),Column("stop_price",Numeric),
    uid("parent_order_identity_id"),Column("relationship_state",String(16)),Column("oca_group_key",String(160)),
    Column("oca_type",Integer),Column("outside_regular_hours",Boolean),Column("transmit",Boolean),
    Column("origin_classification",String(24)),Column("leg_index",Integer),
    Column("instrument_id",UUID(as_uuid=True),ForeignKey("brokerage_instruments.id",name="fk_boo_instrument",ondelete="RESTRICT")),
    Column("leg_action",String(8)),Column("leg_ratio",Integer),Column("leg_exchange",String(32)),
    Column("oms_order_id",UUID(as_uuid=True),ForeignKey("oms_orders.id",name="fk_boo_oms_order",ondelete="RESTRICT")),
    Column("oms_attempt_id",UUID(as_uuid=True),ForeignKey("oms_order_attempts.id",name="fk_boo_oms_attempt",ondelete="RESTRICT")),
    uid("oms_snapshot_organization_id"),Column("oms_snapshot_environment",String(10)),
    uid("oms_snapshot_attempt_order_id"),
    uid("linked_financial_event_id"),Column("expected_state_count",Integer),Column("expected_leg_count",Integer),
    Column("expected_claim_count",Integer),Column("capture_completed",Boolean),
    ts("observed_at"),ts("recorded_at"),Column("source_row_sha256",LargeBinary,nullable=False),
    Column("normalized_sha256",LargeBinary,nullable=False),Column("schema_version",Integer,nullable=False),
    lock("sealed"),lock("verified"),
    *common("boo"),fk("brokerage_evidence_batches","evidence_batch_id","fk_boo_batch"),
    fk("brokerage_session_generations","session_generation_id","fk_boo_session"),
    ForeignKeyConstraint(
        ["organization_id","brokerage_account_id","session_generation_id",
         "broker_client_id","broker_session_order_id","order_identity_id"],
        ["brokerage_session_order_aliases.organization_id","brokerage_session_order_aliases.brokerage_account_id",
         "brokerage_session_order_aliases.session_generation_id","brokerage_session_order_aliases.broker_client_id",
         "brokerage_session_order_aliases.broker_session_order_id","brokerage_session_order_aliases.order_identity_id"],
        name="fk_boo_alias_binding",ondelete="RESTRICT"),
    fk("brokerage_order_identities","order_identity_id","fk_boo_identity"),
    fk("brokerage_order_identities","parent_order_identity_id","fk_boo_parent_identity"),
    fk("brokerage_order_observations","parent_observation_id","fk_boo_parent"),
    fk("brokerage_account_events","linked_financial_event_id","fk_boo_event"),
    UniqueConstraint("evidence_batch_id","source_row_sha256",name="uq_boo_source"),
    ck("boo","locked","verified=false"),
    ck("boo","time","isfinite(observed_at) AND isfinite(recorded_at) AND observed_at<=recorded_at"),
    ck("boo","digest","octet_length(source_row_sha256)=32 AND octet_length(normalized_sha256)=32 AND schema_version>0"),
    ck("boo","alias","(broker_client_id IS NULL AND broker_session_order_id IS NULL) OR (record_kind='ORDER_STATE' AND broker_client_id IS NOT NULL AND broker_client_id>=0 AND broker_session_order_id IS NOT NULL)"),
    ck("boo","parent_identity","parent_order_identity_id IS NULL OR (record_kind='ORDER_STATE' AND parent_order_identity_id<>order_identity_id)"),
    ck("boo","kind","record_kind IN ('CAPTURE','ORDER_STATE','ORDER_LEG','OMS_MAPPING_CLAIM','EXECUTION_LINK_CLAIM')"),
    ck("boo","shape","""(
      record_kind='CAPTURE' AND parent_observation_id IS NULL AND order_identity_id IS NULL
      AND expected_state_count IS NOT NULL AND expected_state_count>=0 AND capture_completed IS NOT NULL
      AND expected_leg_count IS NULL AND expected_claim_count IS NULL
    ) OR (
      record_kind='ORDER_STATE' AND parent_observation_id IS NOT NULL AND order_identity_id IS NOT NULL
      AND expected_state_count IS NULL AND capture_completed IS NULL
      AND expected_leg_count IS NOT NULL AND expected_leg_count>0
      AND expected_claim_count IS NOT NULL AND expected_claim_count>=0
      AND broker_status IS NOT NULL AND length(trim(broker_status))>0
      AND order_type IS NOT NULL AND length(trim(order_type))>0
      AND side IS NOT NULL AND side IN ('BUY','SELL')
      AND time_in_force IS NOT NULL AND length(trim(time_in_force))>0
      AND relationship_state IS NOT NULL AND relationship_state IN ('NONE','RESOLVED','UNKNOWN')
      AND (relationship_state='RESOLVED')=(parent_order_identity_id IS NOT NULL)
      AND origin_classification IS NOT NULL AND origin_classification IN ('UNATTRIBUTED','EXTERNAL_CLAIM','OMS_CLAIM','AMBIGUOUS')
    ) OR (
      record_kind IN ('ORDER_LEG','OMS_MAPPING_CLAIM','EXECUTION_LINK_CLAIM')
      AND parent_observation_id IS NOT NULL AND order_identity_id IS NOT NULL AND sealed
      AND expected_state_count IS NULL AND capture_completed IS NULL AND expected_leg_count IS NULL AND expected_claim_count IS NULL
    )"""),
    ck("boo","state_fields","record_kind='ORDER_STATE' OR (broker_status IS NULL AND order_type IS NULL AND side IS NULL AND time_in_force IS NULL AND total_quantity IS NULL AND filled_quantity IS NULL AND remaining_quantity IS NULL AND limit_price IS NULL AND stop_price IS NULL AND relationship_state IS NULL AND oca_group_key IS NULL AND oca_type IS NULL AND outside_regular_hours IS NULL AND transmit IS NULL AND origin_classification IS NULL)"),
    ck("boo","qty",f"(total_quantity IS NULL AND filled_quantity IS NULL AND remaining_quantity IS NULL) OR (total_quantity IS NOT NULL AND filled_quantity IS NOT NULL AND remaining_quantity IS NOT NULL AND {number('total_quantity')} AND {number('filled_quantity')} AND {number('remaining_quantity')} AND total_quantity>0 AND filled_quantity>=0 AND remaining_quantity>=0 AND total_quantity=filled_quantity+remaining_quantity)"),
    ck("boo","prices",f"(limit_price IS NULL OR {number('limit_price')}) AND (stop_price IS NULL OR {number('stop_price')})"),
    ck("boo","oca","(oca_group_key IS NULL AND oca_type IS NULL) OR (oca_group_key IS NOT NULL AND length(trim(oca_group_key))>0 AND oca_type IS NOT NULL AND oca_type IN (1,2,3))"),
    ck("boo","leg","(record_kind='ORDER_LEG' AND leg_index IS NOT NULL AND leg_index>=0 AND instrument_id IS NOT NULL AND leg_action IS NOT NULL AND leg_action IN ('BUY','SELL') AND leg_ratio IS NOT NULL AND leg_ratio>0 AND leg_exchange IS NOT NULL AND length(trim(leg_exchange))>0) OR (record_kind<>'ORDER_LEG' AND leg_index IS NULL AND instrument_id IS NULL AND leg_action IS NULL AND leg_ratio IS NULL AND leg_exchange IS NULL)"),
    ck("boo","mapping","(record_kind='OMS_MAPPING_CLAIM' AND oms_order_id IS NOT NULL) OR (record_kind<>'OMS_MAPPING_CLAIM' AND oms_order_id IS NULL AND oms_attempt_id IS NULL)"),
    ck("boo","oms_snapshot","""(
      record_kind='OMS_MAPPING_CLAIM'
      AND oms_snapshot_organization_id IS NOT NULL AND oms_snapshot_organization_id=organization_id
      AND oms_snapshot_environment IS NOT NULL AND oms_snapshot_environment='paper'
      AND ((oms_attempt_id IS NULL AND oms_snapshot_attempt_order_id IS NULL)
        OR (oms_attempt_id IS NOT NULL AND oms_snapshot_attempt_order_id IS NOT NULL
            AND oms_snapshot_attempt_order_id=oms_order_id))
    ) OR (
      record_kind<>'OMS_MAPPING_CLAIM' AND oms_snapshot_organization_id IS NULL
      AND oms_snapshot_environment IS NULL AND oms_snapshot_attempt_order_id IS NULL
    )"""),
    ck("boo","execution","(record_kind='EXECUTION_LINK_CLAIM')=(linked_financial_event_id IS NOT NULL)"))
Index("uq_boo_capture_order",observations.c.parent_observation_id,observations.c.order_identity_id,unique=True,postgresql_where=text("record_kind='ORDER_STATE'"))
Index("uq_boo_leg_index",observations.c.parent_observation_id,observations.c.leg_index,unique=True,postgresql_where=text("record_kind='ORDER_LEG'"))
Index("uq_boo_capture_alias",observations.c.parent_observation_id,observations.c.broker_client_id,observations.c.broker_session_order_id,unique=True,postgresql_where=text("record_kind='ORDER_STATE' AND broker_client_id IS NOT NULL"))
Index("uq_boo_state_event",observations.c.parent_observation_id,observations.c.linked_financial_event_id,unique=True,postgresql_where=text("record_kind='EXECUTION_LINK_CLAIM'"))

runs=Table("brokerage_reconciliation_runs",metadata,uid(primary_key=True),*scope(),uid("order_capture_id",nullable=False),
    uid("position_evidence_batch_id"),uid("balance_evidence_batch_id"),uid("baseline_id"),
    uid("session_generation_id",nullable=False),ts("started_at"),ts("completed_at"),ts("ledger_cutoff_at",True),
    Column("algorithm_version",Integer,nullable=False),Column("input_manifest_sha256",LargeBinary,nullable=False),
    Column("result_sha256",LargeBinary,nullable=False),Column("diagnostic_status",String(24),nullable=False),
    Column("positions_match",Boolean),Column("orders_match",Boolean),Column("balances_match",Boolean),
    lock("history_verified"),lock("full_orders_verified"),lock("balances_verified"),lock("execution_authorized"),
    Column("findings",JSONB,nullable=False),
    *common("brr"),fk("brokerage_order_observations","order_capture_id","fk_brr_capture"),
    fk("brokerage_session_generations","session_generation_id","fk_brr_session"),
    fk("brokerage_evidence_batches","position_evidence_batch_id","fk_brr_positions"),
    fk("brokerage_evidence_batches","balance_evidence_batch_id","fk_brr_balances"),
    fk("brokerage_account_baselines","baseline_id","fk_brr_baseline"),
    ck("brr","locked","NOT history_verified AND NOT full_orders_verified AND NOT balances_verified AND NOT execution_authorized"),
    ck("brr","time","isfinite(started_at) AND isfinite(completed_at) AND started_at<=completed_at AND (ledger_cutoff_at IS NULL OR (isfinite(ledger_cutoff_at) AND ledger_cutoff_at<=completed_at))"),
    ck("brr","shape","algorithm_version>0 AND octet_length(input_manifest_sha256)=32 AND octet_length(result_sha256)=32 AND jsonb_typeof(findings)='array'"),
    ck("brr","status","diagnostic_status IN ('UNAVAILABLE','INCOMPLETE','MISMATCH','REJECTED')"),
    ck("brr","no_match","positions_match IS DISTINCT FROM true AND orders_match IS DISTINCT FROM true AND balances_match IS DISTINCT FROM true"))
TABLES=(sessions,identities,aliases,observations,runs)

class BrokerageOrderIdentity(Base):
    __table__=identities

class BrokerageOrderObservation(Base):
    __table__=observations

class BrokerageReconciliationRun(Base):
    __table__=runs
