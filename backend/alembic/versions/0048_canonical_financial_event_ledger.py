"""OPS-4.6C.2B, revision 0048, predecessor 0047."""
from alembic import op
from sqlalchemy import MetaData
from sqlalchemy import (Table, Column, String, Integer, BigInteger, DateTime, Date, Numeric, LargeBinary, Boolean, ForeignKey, ForeignKeyConstraint, UniqueConstraint, CheckConstraint, Index, text, func)
from sqlalchemy.dialects.postgresql import UUID

metadata=MetaData()
Table("brokerage_accounts",metadata,Column("id",UUID(as_uuid=True),primary_key=True),Column("organization_id",UUID(as_uuid=True)))
Table("brokerage_evidence_batches",metadata,Column("id",UUID(as_uuid=True),primary_key=True),Column("organization_id",UUID(as_uuid=True)),Column("brokerage_account_id",UUID(as_uuid=True)))
Table("brokerage_instruments",metadata,Column("id",UUID(as_uuid=True),primary_key=True))
def uid(n="id", **kw):
    return Column(n, UUID(as_uuid=True), **kw)

def scope():
    return [uid("organization_id", nullable=False), uid("brokerage_account_id", nullable=False)]

def scoped_fk(table, col, name):
    return ForeignKeyConstraint(["organization_id","brokerage_account_id",col],
        [table+".organization_id",table+".brokerage_account_id",table+".id"],name=name,ondelete="RESTRICT")

def common(prefix):
    return [ForeignKeyConstraint(["organization_id","brokerage_account_id"],
        ["brokerage_accounts.organization_id","brokerage_accounts.id"],name="fk_"+prefix+"_account",ondelete="RESTRICT"),
        UniqueConstraint("organization_id","brokerage_account_id","id",name="uq_"+prefix+"_scope")]

def ts(n):
    return Column(n,DateTime(timezone=True),nullable=False)

def ck(prefix,n,expr):
    return CheckConstraint(expr,name="ck_"+prefix+"_"+n)

def finite(n,bound):
    return f"({n} > -1e{bound} AND {n} < 1e{bound} AND scale({n}) <= 12)"

CATEGORIES="('SETTLED_CASH','UNSETTLED_RECEIVABLE','UNSETTLED_PAYABLE','UNCLASSIFIED')"
baselines=Table("brokerage_account_baselines",metadata,uid(primary_key=True),*scope(),
    uid("evidence_batch_id",nullable=False),ts("effective_at"),ts("recorded_at"),
    Column("baseline_version",Integer,nullable=False),uid("supersedes_baseline_id"),
    Column("expected_position_count",BigInteger,nullable=False),Column("expected_cash_count",BigInteger,nullable=False),
    Column("manifest_sha256",LargeBinary,nullable=False),Column("verified",Boolean,nullable=False,server_default=text("false")),
    Column("sealed",Boolean,nullable=False,server_default=text("false")),
    *common("bab"),scoped_fk("brokerage_evidence_batches","evidence_batch_id","fk_bab_batch"),
    scoped_fk("brokerage_account_baselines","supersedes_baseline_id","fk_bab_prior"),
    UniqueConstraint("brokerage_account_id","effective_at","baseline_version",name="uq_bab_version"),
    UniqueConstraint("supersedes_baseline_id",name="uq_bab_successor"),
    ck("bab","locked","verified = false"),
    ck("bab","time","isfinite(effective_at) AND isfinite(recorded_at) AND effective_at <= recorded_at"),
    ck("bab","shape","expected_position_count >= 0 AND expected_cash_count >= 0 AND octet_length(manifest_sha256)=32"),
    ck("bab","revision","(baseline_version=1 AND supersedes_baseline_id IS NULL) OR (baseline_version>1 AND supersedes_baseline_id IS NOT NULL)"))
positions=Table("brokerage_baseline_positions",metadata,uid(primary_key=True),*scope(),uid("baseline_id",nullable=False),
    Column("instrument_id",UUID(as_uuid=True),ForeignKey("brokerage_instruments.id",name="fk_bbp_instrument",ondelete="RESTRICT"),nullable=False),
    Column("provider_instrument_id",String(160),nullable=False),Column("signed_quantity",Numeric,nullable=False),
    *common("bbp"),scoped_fk("brokerage_account_baselines","baseline_id","fk_bbp_baseline"),
    UniqueConstraint("baseline_id","provider_instrument_id",name="uq_bbp_contract"),
    ck("bbp","quantity",finite("signed_quantity",24)+" AND signed_quantity <> 0"))
cash=Table("brokerage_baseline_cash",metadata,uid(primary_key=True),*scope(),uid("baseline_id",nullable=False),
    Column("currency",String(12),nullable=False),Column("balance_category",String(32),nullable=False),
    Column("signed_amount",Numeric,nullable=False),*common("bbc"),scoped_fk("brokerage_account_baselines","baseline_id","fk_bbc_baseline"),
    UniqueConstraint("baseline_id","currency","balance_category",name="uq_bbc_bucket"),
    ck("bbc","currency","currency ~ '^[A-Z][A-Z0-9]{2,11}$'"),
    ck("bbc","category",f"balance_category IN {CATEGORIES}"),
    ck("bbc","amount",finite("signed_amount",30)+" AND (balance_category <> 'UNSETTLED_RECEIVABLE' OR signed_amount>=0) AND (balance_category <> 'UNSETTLED_PAYABLE' OR signed_amount<=0)"))
events=Table("brokerage_account_events",metadata,uid(primary_key=True),*scope(),uid("evidence_batch_id",nullable=False),
    Column("record_kind",String(24),nullable=False),Column("event_namespace",String(32),nullable=False),
    Column("provider_event_key",String(200),nullable=False),Column("event_version",Integer,nullable=False),
    Column("event_type",String(32),nullable=False),Column("revision_action",String(16),nullable=False),
    ts("effective_at"),ts("recorded_at"),uid("supersedes_event_id"),uid("canonical_event_id"),
    Column("source_row_sha256",LargeBinary,nullable=False),Column("economic_sha256",LargeBinary,nullable=False),
    Column("expected_movement_count",BigInteger,nullable=False),Column("normalization_version",Integer,nullable=False),
    Column("sealed",Boolean,nullable=False,server_default=text("false")),
    *common("bae"),scoped_fk("brokerage_evidence_batches","evidence_batch_id","fk_bae_batch"),
    scoped_fk("brokerage_account_events","supersedes_event_id","fk_bae_prior"),
    scoped_fk("brokerage_account_events","canonical_event_id","fk_bae_canonical"),
    UniqueConstraint("supersedes_event_id",name="uq_bae_successor"),
    UniqueConstraint("evidence_batch_id","source_row_sha256",name="uq_bae_source_row"),
    ck("bae","time","isfinite(effective_at) AND isfinite(recorded_at) AND effective_at <= recorded_at"),
    ck("bae","identity","length(trim(event_namespace))>0 AND length(trim(provider_event_key))>0 AND normalization_version>0 AND event_version>0"),
    ck("bae","digest","octet_length(source_row_sha256)=32 AND octet_length(economic_sha256)=32"),
    ck("bae","type","event_type IN ('EXECUTION','COMMISSION','SETTLEMENT','TRANSFER','DIVIDEND','CORPORATE_ACTION','ASSIGNMENT','EXERCISE','EXPIRATION','INTEREST')"),
    ck("bae","shape","(record_kind='SOURCE_OBSERVATION' AND canonical_event_id IS NOT NULL AND supersedes_event_id IS NULL AND revision_action='OBSERVE' AND expected_movement_count=0) OR (record_kind='CANONICAL_EVENT' AND canonical_event_id IS NULL AND ((revision_action='ORIGINAL' AND event_version=1 AND supersedes_event_id IS NULL AND expected_movement_count>0) OR (revision_action='REPLACE' AND event_version>1 AND supersedes_event_id IS NOT NULL AND expected_movement_count>0) OR (revision_action='VOID' AND event_version>1 AND supersedes_event_id IS NOT NULL AND expected_movement_count=0)))"))
Index("uq_bae_canonical_revision",events.c.brokerage_account_id,events.c.event_namespace,events.c.provider_event_key,events.c.event_version,unique=True,postgresql_where=text("record_kind='CANONICAL_EVENT'"))
movements=Table("brokerage_event_movements",metadata,uid(primary_key=True),*scope(),uid("event_id",nullable=False),
    Column("movement_index",Integer,nullable=False),Column("movement_type",String(16),nullable=False),
    Column("instrument_id",UUID(as_uuid=True),ForeignKey("brokerage_instruments.id",name="fk_bem_instrument",ondelete="RESTRICT")),
    Column("currency",String(12)),Column("balance_category",String(32)),Column("signed_quantity",Numeric),Column("signed_amount",Numeric),
    Column("settlement_date",Date),ts("effective_at"),
    *common("bem"),scoped_fk("brokerage_account_events","event_id","fk_bem_event"),
    UniqueConstraint("event_id","movement_index",name="uq_bem_index"),
    ck("bem","time","isfinite(effective_at) AND (settlement_date IS NULL OR isfinite(settlement_date))"),
    ck("bem","index","movement_index>=0"),
    ck("bem","shape",f"(movement_type='POSITION' AND instrument_id IS NOT NULL AND signed_quantity IS NOT NULL AND {finite('signed_quantity',24)} AND signed_quantity<>0 AND currency IS NULL AND balance_category IS NULL AND signed_amount IS NULL AND settlement_date IS NULL) OR (movement_type='CASH' AND instrument_id IS NULL AND signed_quantity IS NULL AND currency IS NOT NULL AND currency ~ '^[A-Z][A-Z0-9]{{2,11}}$' AND balance_category IS NOT NULL AND balance_category IN {CATEGORIES} AND signed_amount IS NOT NULL AND {finite('signed_amount',30)} AND signed_amount<>0)"))
TABLES=(baselines,positions,cash,events,movements)

revision="0048"
down_revision="0047"
branch_labels=None
depends_on=None
FUNCTIONS=(
    """CREATE FUNCTION ops48_parent() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE prior record; evidence record;
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'immutable ledger' USING ERRCODE='55000'; END IF;
 IF TG_OP='UPDATE' THEN
   IF OLD.sealed OR NOT NEW.sealed OR (to_jsonb(OLD)-'sealed') IS DISTINCT FROM (to_jsonb(NEW)-'sealed') THEN
      RAISE EXCEPTION 'only one seal transition allowed' USING ERRCODE='55000'; END IF;
   IF TG_TABLE_NAME='brokerage_account_baselines' THEN
     IF NEW.expected_position_count<>(SELECT count(*) FROM brokerage_baseline_positions WHERE baseline_id=NEW.id)
       OR NEW.expected_cash_count<>(SELECT count(*) FROM brokerage_baseline_cash WHERE baseline_id=NEW.id) THEN RAISE EXCEPTION 'baseline count mismatch'; END IF;
   ELSE
     IF NEW.expected_movement_count<>(SELECT count(*) FROM brokerage_event_movements WHERE event_id=NEW.id) THEN RAISE EXCEPTION 'movement count mismatch'; END IF;
     IF NEW.expected_movement_count>0 AND (SELECT max(movement_index) FROM brokerage_event_movements WHERE event_id=NEW.id)<>NEW.expected_movement_count-1 THEN RAISE EXCEPTION 'movement index gap'; END IF;
     IF NEW.event_type='SETTLEMENT' AND NEW.record_kind='CANONICAL_EVENT' AND NEW.revision_action<>'VOID' THEN
       IF EXISTS (SELECT 1 FROM brokerage_event_movements WHERE event_id=NEW.id AND (movement_type<>'CASH' OR balance_category='UNCLASSIFIED' OR (balance_category='UNSETTLED_PAYABLE' AND signed_amount<=0) OR (balance_category='UNSETTLED_RECEIVABLE' AND signed_amount>=0)))
       OR EXISTS (SELECT 1 FROM brokerage_event_movements WHERE event_id=NEW.id GROUP BY currency HAVING sum(signed_amount)<>0 OR count(*) FILTER (WHERE balance_category='SETTLED_CASH')=0 OR count(*) FILTER (WHERE balance_category IN ('UNSETTLED_PAYABLE','UNSETTLED_RECEIVABLE'))=0)
       THEN RAISE EXCEPTION 'invalid settlement transfer'; END IF;
     END IF;
   END IF;
   RETURN NEW;
 END IF;
 IF NEW.sealed THEN RAISE EXCEPTION 'insert unsealed then seal'; END IF;
 SELECT * INTO evidence FROM brokerage_evidence_batches WHERE id=NEW.evidence_batch_id;
 IF NOT FOUND OR evidence.organization_id<>NEW.organization_id OR evidence.brokerage_account_id<>NEW.brokerage_account_id OR evidence.source_type<>'synthetic' OR evidence.completion_status<>'complete' OR NEW.recorded_at<evidence.received_at THEN RAISE EXCEPTION 'invalid evidence batch'; END IF;
 IF TG_TABLE_NAME='brokerage_account_baselines' THEN
   IF NEW.supersedes_baseline_id IS NOT NULL THEN
     SELECT * INTO prior FROM brokerage_account_baselines WHERE id=NEW.supersedes_baseline_id;
     IF NOT FOUND OR NOT prior.sealed OR prior.organization_id<>NEW.organization_id OR prior.brokerage_account_id<>NEW.brokerage_account_id OR prior.effective_at<>NEW.effective_at OR prior.baseline_version+1<>NEW.baseline_version OR NEW.recorded_at<prior.recorded_at THEN RAISE EXCEPTION 'invalid baseline predecessor'; END IF;
   END IF;
 ELSE
   IF NEW.record_kind='SOURCE_OBSERVATION' THEN
     SELECT * INTO prior FROM brokerage_account_events WHERE id=NEW.canonical_event_id;
     IF NOT FOUND OR NOT prior.sealed OR prior.record_kind<>'CANONICAL_EVENT' OR prior.organization_id<>NEW.organization_id OR prior.brokerage_account_id<>NEW.brokerage_account_id OR prior.event_namespace<>NEW.event_namespace OR prior.provider_event_key<>NEW.provider_event_key OR prior.event_version<>NEW.event_version OR prior.event_type<>NEW.event_type OR prior.effective_at<>NEW.effective_at OR prior.economic_sha256<>NEW.economic_sha256 OR prior.normalization_version<>NEW.normalization_version THEN RAISE EXCEPTION 'observation mismatch'; END IF;
   ELSIF NEW.supersedes_event_id IS NOT NULL THEN
     SELECT * INTO prior FROM brokerage_account_events WHERE id=NEW.supersedes_event_id;
     IF NOT FOUND OR NOT prior.sealed OR prior.record_kind<>'CANONICAL_EVENT' OR prior.revision_action='VOID' OR prior.organization_id<>NEW.organization_id OR prior.brokerage_account_id<>NEW.brokerage_account_id OR prior.event_namespace<>NEW.event_namespace OR prior.provider_event_key<>NEW.provider_event_key OR prior.event_version+1<>NEW.event_version OR NEW.recorded_at<prior.recorded_at OR prior.event_type<>NEW.event_type OR prior.normalization_version<>NEW.normalization_version THEN RAISE EXCEPTION 'invalid event predecessor'; END IF;
   END IF;
 END IF;
 RETURN NEW;
END $$""",
    """CREATE FUNCTION ops48_require_sealed() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE ok boolean;
BEGIN
 EXECUTE format('SELECT sealed FROM %I.%I WHERE id=$1',TG_TABLE_SCHEMA,TG_TABLE_NAME) INTO ok USING NEW.id;
 IF ok IS DISTINCT FROM true THEN RAISE EXCEPTION 'unsealed ledger parent at commit'; END IF;
 RETURN NULL;
END $$""",
    """CREATE FUNCTION ops48_child() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE p record; inst record;
BEGIN
 IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'immutable ledger child' USING ERRCODE='55000'; END IF;
 IF TG_TABLE_NAME='brokerage_event_movements' THEN
   SELECT * INTO p FROM brokerage_account_events WHERE id=NEW.event_id FOR UPDATE;
   IF NOT FOUND OR p.sealed OR p.record_kind<>'CANONICAL_EVENT' OR p.revision_action='VOID' OR p.effective_at<>NEW.effective_at THEN RAISE EXCEPTION 'invalid movement parent'; END IF;
 ELSE
   SELECT * INTO p FROM brokerage_account_baselines WHERE id=NEW.baseline_id FOR UPDATE;
   IF NOT FOUND OR p.sealed THEN RAISE EXCEPTION 'invalid baseline parent'; END IF;
 END IF;
 IF p.organization_id<>NEW.organization_id OR p.brokerage_account_id<>NEW.brokerage_account_id THEN RAISE EXCEPTION 'child scope mismatch'; END IF;
 IF TG_TABLE_NAME='brokerage_baseline_positions' THEN
   SELECT * INTO inst FROM brokerage_instruments WHERE id=NEW.instrument_id;
   IF NOT FOUND OR inst.provider_instrument_id<>NEW.provider_instrument_id OR (inst.asset_class='option' AND trunc(NEW.signed_quantity)<>NEW.signed_quantity) THEN RAISE EXCEPTION 'instrument mismatch'; END IF;
 ELSIF TG_TABLE_NAME='brokerage_event_movements' THEN
   IF NEW.movement_type='POSITION' THEN
     SELECT * INTO inst FROM brokerage_instruments WHERE id=NEW.instrument_id;
     IF NOT FOUND OR (inst.asset_class='option' AND trunc(NEW.signed_quantity)<>NEW.signed_quantity) THEN RAISE EXCEPTION 'invalid contract quantity'; END IF;
   END IF;
 END IF;
 RETURN NEW;
END $$""",
    """CREATE FUNCTION ops48_no_truncate() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$ BEGIN RAISE EXCEPTION 'immutable ledger' USING ERRCODE='55000'; END $$""",
)
def upgrade():
    for table in TABLES:
        table.create(op.get_bind())
    # Pin the actual ledger schema; pg_catalog first, pg_temp last.
    # Avoid temporary or alternate-schema tables shadowing integrity lookups.
    bind=op.get_bind()
    schema=bind.execute(text('SELECT current_schema()')).scalar_one()
    quoted=bind.dialect.identifier_preparer.quote_schema(schema)
    for statement in FUNCTIONS:
        op.execute(statement.replace('SET search_path FROM CURRENT', f'SET search_path TO pg_catalog, {quoted}, pg_temp'))
    for table in (baselines,events):
        op.execute(f"CREATE TRIGGER ops48_parent BEFORE INSERT OR UPDATE OR DELETE ON {table.name} FOR EACH ROW EXECUTE FUNCTION ops48_parent()")
        op.execute(f"CREATE CONSTRAINT TRIGGER ops48_seal AFTER INSERT ON {table.name} DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ops48_require_sealed()")
    for table in (positions,cash,movements):
        op.execute(f"CREATE TRIGGER ops48_child BEFORE INSERT OR UPDATE OR DELETE ON {table.name} FOR EACH ROW EXECUTE FUNCTION ops48_child()")
    for table in TABLES:
        op.execute(f"CREATE TRIGGER ops48_no_truncate BEFORE TRUNCATE ON {table.name} FOR EACH STATEMENT EXECUTE FUNCTION ops48_no_truncate()")

def downgrade():
    op.execute("LOCK TABLE "+", ".join(t.name for t in TABLES)+" IN ACCESS EXCLUSIVE MODE")
    predicate=" OR ".join(f"EXISTS (SELECT 1 FROM {t.name})" for t in TABLES)
    op.execute("DO $$ BEGIN IF "+predicate+" THEN RAISE EXCEPTION 'refuse populated financial ledger downgrade'; END IF; END $$")
    for table in reversed(TABLES):
        op.drop_table(table.name)
    for name in ("ops48_parent","ops48_require_sealed","ops48_child","ops48_no_truncate"):
        op.execute(f"DROP FUNCTION {name}()")
