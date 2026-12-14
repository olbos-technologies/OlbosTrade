"""OPS-4.6C.2A: inert brokerage identity and provenance schema.

No ingestion, coverage verification, credential access or execution path.
"""
from sqlalchemy import (
    Table, Column, String, Integer, BigInteger, DateTime, Date, Numeric,
    LargeBinary, Boolean, ForeignKey, ForeignKeyConstraint, UniqueConstraint,
    CheckConstraint, Index, func, text,
)
from sqlalchemy.dialects.postgresql import UUID
from app.core.database import Base

# Explicit table definitions are mapped below; migration freezes an independent
# copy of these declarations so future ORM changes cannot rewrite history.
metadata = Base.metadata

def uid(name="id", **kw):
    return Column(name, UUID(as_uuid=True), **kw)

def digest(name):
    return Column(name, LargeBinary, nullable=False)

def timestamp(name):
    return Column(name, DateTime(timezone=True), nullable=False)

def scope():
    return [uid("organization_id", nullable=False), uid("brokerage_account_id", nullable=False)]

def scoped_fk(table, column, name):
    return ForeignKeyConstraint(
        ["organization_id", "brokerage_account_id", column],
        [f"{table}.organization_id", f"{table}.brokerage_account_id", f"{table}.id"],
        name=name, ondelete="RESTRICT",
    )

def account_fk(name):
    return ForeignKeyConstraint(
        ["organization_id", "brokerage_account_id"],
        ["brokerage_accounts.organization_id", "brokerage_accounts.id"],
        name=name, ondelete="RESTRICT",
    )

def scoped_unique(name):
    return UniqueConstraint("organization_id", "brokerage_account_id", "id", name=name)

accounts = Table(
    "brokerage_accounts", metadata,
    uid(primary_key=True),
    Column("organization_id", UUID(as_uuid=True), ForeignKey("organizations.id", name="fk_ba_organization", ondelete="RESTRICT"), nullable=False),
    Column("broker", String(32), nullable=False),
    Column("environment", String(10), nullable=False),
    digest("account_fingerprint"),
    Column("fingerprint_key_version", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("organization_id", "id", name="uq_ba_org_id"),
    UniqueConstraint("broker", "environment", "account_fingerprint", name="uq_ba_identity"),
    CheckConstraint("broker = 'ibkr' AND environment = 'paper'", name="ck_ba_paper_only"),
    CheckConstraint("octet_length(account_fingerprint) = 32", name="ck_ba_digest"),
    # Rotation intentionally blocked until a reviewed cross-version identity protocol exists.
    CheckConstraint("fingerprint_key_version = 1", name="ck_ba_key_version"),
    CheckConstraint("isfinite(created_at)", name="ck_ba_created"),
)

instruments = Table(
    "brokerage_instruments", metadata,
    uid(primary_key=True),
    Column("broker", String(32), nullable=False),
    Column("provider_instrument_id", String(160), nullable=False),
    Column("specification_version", Integer, nullable=False),
    Column("asset_class", String(24), nullable=False),
    Column("symbol", String(64), nullable=False),
    Column("currency", String(12), nullable=False),
    Column("multiplier", Numeric, nullable=False),
    Column("expiration", Date),
    Column("strike", Numeric),
    Column("option_right", String(4)),
    UniqueConstraint("broker", "provider_instrument_id", "specification_version", name="uq_bi_version"),
    CheckConstraint("broker = 'ibkr' AND provider_instrument_id ~ '^[1-9][0-9]*$'", name="ck_bi_identity"),
    CheckConstraint("specification_version > 0", name="ck_bi_version"),
    CheckConstraint("asset_class IN ('equity','option','future','fx','etf','bond','crypto')", name="ck_bi_asset"),
    CheckConstraint("length(trim(symbol)) > 0 AND currency ~ '^[A-Z][A-Z0-9]{2,11}$'", name="ck_bi_labels"),
    CheckConstraint("multiplier > 0 AND multiplier < 1e30 AND scale(multiplier) <= 12", name="ck_bi_multiplier"),
    CheckConstraint("(asset_class = 'option' AND expiration IS NOT NULL AND isfinite(expiration) AND strike IS NOT NULL AND strike > 0 AND strike < 1e30 AND scale(strike) <= 12 AND option_right IS NOT NULL AND option_right IN ('C','P')) OR (asset_class <> 'option' AND (expiration IS NULL OR isfinite(expiration)) AND strike IS NULL AND option_right IS NULL)", name="ck_bi_option"),
)

sources = Table(
    "brokerage_evidence_sources", metadata,
    uid(primary_key=True), *scope(),
    Column("source_type", String(32), nullable=False),
    Column("artifact_ref", String(160), nullable=False),
    digest("content_sha256"),
    Column("parser_version", String(64), nullable=False),
    timestamp("acquired_at"),
    account_fk("fk_bes_account"), scoped_unique("uq_bes_scope"),
    UniqueConstraint("organization_id", "brokerage_account_id", "id", "source_type", name="uq_bes_scope_type"),
    UniqueConstraint("brokerage_account_id", "source_type", "content_sha256", name="uq_bes_content"),
    CheckConstraint("source_type = 'synthetic'", name="ck_bes_synthetic_only"),
    CheckConstraint("artifact_ref ~ '^fixture:[a-zA-Z0-9_-]{1,128}$'", name="ck_bes_artifact"),
    CheckConstraint("octet_length(content_sha256) = 32 AND length(trim(parser_version)) > 0 AND isfinite(acquired_at)", name="ck_bes_provenance"),
)

batches = Table(
    "brokerage_evidence_batches", metadata,
    uid(primary_key=True), *scope(), uid("source_id", nullable=False),
    Column("source_type", String(32), nullable=False),
    timestamp("coverage_start"), timestamp("coverage_end"), timestamp("received_at"),
    Column("schema_version", Integer, nullable=False),
    Column("record_count", BigInteger, nullable=False),
    digest("content_sha256"),
    Column("completion_status", String(16), nullable=False),
    account_fk("fk_beb_account"), scoped_unique("uq_beb_scope"),
    ForeignKeyConstraint(
        ["organization_id","brokerage_account_id","source_id","source_type"],
        ["brokerage_evidence_sources.organization_id","brokerage_evidence_sources.brokerage_account_id","brokerage_evidence_sources.id","brokerage_evidence_sources.source_type"],
        name="fk_beb_source", ondelete="RESTRICT",
    ),
    UniqueConstraint("source_id","content_sha256", name="uq_beb_content"),
    CheckConstraint("source_type = 'synthetic'", name="ck_beb_synthetic_only"),
    CheckConstraint("isfinite(coverage_start) AND isfinite(coverage_end) AND isfinite(received_at) AND coverage_start <= coverage_end AND coverage_end <= received_at", name="ck_beb_interval"),
    CheckConstraint("schema_version > 0 AND record_count >= 0 AND octet_length(content_sha256) = 32", name="ck_beb_shape"),
    CheckConstraint("completion_status IN ('complete','incomplete','rejected')", name="ck_beb_status"),
)

attestations = Table(
    "brokerage_coverage_attestations", metadata,
    uid(primary_key=True), *scope(), uid("batch_id", nullable=False),
    Column("event_category", String(64), nullable=False),
    timestamp("coverage_start"), timestamp("coverage_end"), timestamp("reviewed_at"),
    Column("methodology", String(160), nullable=False),
    Column("limitations", String(512), nullable=False),
    Column("verified", Boolean, nullable=False, server_default=text("false")),
    account_fk("fk_bca_account"), scoped_fk("brokerage_evidence_batches","batch_id","fk_bca_batch"),
    scoped_unique("uq_bca_scope"),
    CheckConstraint("verified = false", name="ck_bca_never_verified"),
    CheckConstraint("isfinite(coverage_start) AND isfinite(coverage_end) AND isfinite(reviewed_at) AND coverage_start <= coverage_end AND coverage_end <= reviewed_at", name="ck_bca_interval"),
    CheckConstraint("length(trim(event_category)) > 0 AND length(trim(methodology)) > 0 AND length(trim(limitations)) > 0", name="ck_bca_review"),
)

Index("ix_bes_account", sources.c.organization_id, sources.c.brokerage_account_id)
Index("ix_beb_account_time", batches.c.organization_id, batches.c.brokerage_account_id, batches.c.received_at)
Index("ix_bca_batch", attestations.c.batch_id)

class BrokerageAccount(Base):
    __table__ = accounts

class BrokerageInstrument(Base):
    __table__ = instruments

class BrokerageEvidenceSource(Base):
    __table__ = sources

class BrokerageEvidenceBatch(Base):
    __table__ = batches

class BrokerageCoverageAttestation(Base):
    __table__ = attestations
