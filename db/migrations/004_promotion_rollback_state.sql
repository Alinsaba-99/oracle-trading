-- AC-09 disposable pending-order simulator state. The PAPER v1 and Intel
-- migrations are unchanged. Apply under the migration-owner transaction.
CREATE TABLE public.promotion_rollout_state (
    account_id UUID PRIMARY KEY REFERENCES public.accounts(account_id),
    champion_id TEXT NOT NULL,
    challenger_id TEXT,
    challenger_manifest_digest TEXT CHECK (challenger_manifest_digest ~ '^[0-9a-f]{64}$'),
    champion_manifest_digest TEXT NOT NULL CHECK (champion_manifest_digest ~ '^[0-9a-f]{64}$'),
    state TEXT NOT NULL CHECK (state IN ('CHAMPION_ONLY','CHALLENGER_ACTIVE','DRAINING_CHALLENGER','PAUSED')),
    blocked_at TIMESTAMPTZ,
    resumed_at TIMESTAMPTZ,
    pause_reason TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((challenger_id IS NULL) = (challenger_manifest_digest IS NULL)),
    CHECK (challenger_id IS NULL OR challenger_id <> champion_id),
    CHECK (state NOT IN ('CHALLENGER_ACTIVE','DRAINING_CHALLENGER') OR challenger_id IS NOT NULL),
    CHECK (state <> 'DRAINING_CHALLENGER' OR blocked_at IS NOT NULL),
    CHECK ((state = 'PAUSED') = (pause_reason IS NOT NULL))
);

CREATE TABLE public.inflight_orders (
    intent_id UUID PRIMARY KEY,
    account_id UUID NOT NULL REFERENCES public.accounts(account_id),
    client_order_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    rollout_role TEXT NOT NULL CHECK (rollout_role IN ('champion','challenger')),
    instrument_id TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy','sell')),
    quantity NUMERIC(20,8) NOT NULL CHECK (quantity > 0),
    state TEXT NOT NULL CHECK (state IN (
        'PENDING','UNKNOWN','RECONCILED_FILLED','RECONCILED_CANCELLED','RECONCILED_REJECTED'
    )),
    broker_order_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    UNIQUE (account_id, client_order_id),
    UNIQUE (account_id, broker_order_id),
    CHECK ((state NOT IN ('PENDING','UNKNOWN')) = (resolved_at IS NOT NULL)),
    CHECK (state NOT IN ('PENDING','RECONCILED_FILLED') OR broker_order_id IS NOT NULL)
);

CREATE INDEX inflight_unresolved_account_idx ON public.inflight_orders(account_id)
    WHERE state IN ('PENDING','UNKNOWN');
REVOKE ALL ON public.promotion_rollout_state, public.inflight_orders FROM PUBLIC;
