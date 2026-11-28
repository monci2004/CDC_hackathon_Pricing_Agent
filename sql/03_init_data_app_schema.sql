-- ============================================================================
-- 03_init_data_app_schema.sql
-- Initialisation idempotente des tables de résultats et d'audit (LECTURE / ÉCRITURE)
-- ============================================================================
-- Commande d'exécution :
--   psql -h <PG_HOST> -U <PG_USER> -d <PG_DATABASE> -f sql/03_init_data_app_schema.sql
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS app_audit;

-- ----------------------------------------------------------------------------
-- TABLE 1 : pricing_runs
-- Stocke chaque exécution complète de pricing d'une obligation à une date
-- d'observation donnée (résultats financiers + contrôle contradictoire + audit).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_audit.pricing_runs (
    run_id                    UUID PRIMARY KEY,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Contexte de la demande
    date_observation          DATE NOT NULL,
    data_source_mode          VARCHAR(32) NOT NULL DEFAULT 'postgresql', -- 'postgresql' | 'mcp' | 'mock'
    demande_utilisateur_brute TEXT,

    -- Caractéristiques structurées de l'obligation cible
    emetteur                  VARCHAR(150) NOT NULL,
    secteur                   VARCHAR(100),
    rating                    VARCHAR(16),
    seniorite                 VARCHAR(64),
    devise                    VARCHAR(10) NOT NULL DEFAULT 'EUR',
    maturite_annees           NUMERIC(8, 4) NOT NULL,
    type_taux                 VARCHAR(32) DEFAULT 'FIXED',
    type_call                 VARCHAR(64),
    label_esg                 VARCHAR(64),
    caracteristiques_json     JSONB,

    -- Résultats du moteur financier déterministe
    niveau_complexite         VARCHAR(20) NOT NULL,    -- 'SIMPLE' | 'INTERMEDIAIRE' | 'COMPLEXE'
    methode_retenue           VARCHAR(120) NOT NULL,
    nb_comparables_retenus    INTEGER NOT NULL DEFAULT 0,
    z_spread_estime_bps       NUMERIC(10, 2) NOT NULL,
    z_spread_ic_bas_bps       NUMERIC(10, 2),
    z_spread_ic_haut_bps      NUMERIC(10, 2),
    taux_swap_eur6m_pct       NUMERIC(8, 4) NOT NULL,
    yield_estime_pct          NUMERIC(8, 4) NOT NULL,
    explication_methodologie  TEXT NOT NULL,

    -- Contrôle contradictoire & résilience
    verdict_contradictoire    VARCHAR(32) NOT NULL,    -- 'VALIDE' | 'VALIDE_AVEC_RESERVES' | 'A_REVOIR'
    alertes_contradictoires   JSONB,
    resilience_max_ecart_bps  NUMERIC(10, 2),

    -- Frugalité & métriques d'exécution
    llm_modele                VARCHAR(64),
    llm_tokens_entree         INTEGER NOT NULL DEFAULT 0,
    llm_tokens_sortie         INTEGER NOT NULL DEFAULT 0,
    mcp_appels_nb             INTEGER NOT NULL DEFAULT 0,
    duree_totale_ms           INTEGER,

    -- Traçabilité Mail
    audit_mail_destinataire   VARCHAR(150) NOT NULL DEFAULT 'audit@example.com',
    audit_mail_statut         VARCHAR(32) NOT NULL DEFAULT 'NON_ENVOYE',
    audit_mail_envoye_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pricing_runs_date_emetteur
    ON app_audit.pricing_runs (date_observation, emetteur);

CREATE INDEX IF NOT EXISTS idx_pricing_runs_created_at
    ON app_audit.pricing_runs (created_at DESC);


-- ----------------------------------------------------------------------------
-- TABLE 2 : pricing_panel_details
-- Détaille chaque obligation comparable évaluée (retenue ou écartée avec motif).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_audit.pricing_panel_details (
    detail_id                 BIGSERIAL PRIMARY KEY,
    run_id                    UUID NOT NULL
                              REFERENCES app_audit.pricing_runs(run_id)
                              ON DELETE CASCADE,

    isin                      VARCHAR(32) NOT NULL,
    emetteur                  VARCHAR(150) NOT NULL,
    secteur                   VARCHAR(100),
    rating                    VARCHAR(16),
    seniorite                 VARCHAR(64),
    maturite_annees           NUMERIC(8, 4) NOT NULL,
    type_call                 VARCHAR(64),
    label_esg                 VARCHAR(64),
    z_spread_bps              NUMERIC(10, 2) NOT NULL,
    yield_pct                 NUMERIC(8, 4),

    retenue_dans_panel        BOOLEAN NOT NULL DEFAULT TRUE,
    score_similarite          NUMERIC(6, 4) NOT NULL,
    poids_pricing             NUMERIC(8, 6) NOT NULL DEFAULT 0,
    motif_selection_exclusion TEXT
);

CREATE INDEX IF NOT EXISTS idx_panel_details_run_id
    ON app_audit.pricing_panel_details (run_id);


-- ----------------------------------------------------------------------------
-- TABLE 3 : pricing_audit_events
-- Journal pas à pas du workflow (carnet de bord technique et métier).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_audit.pricing_audit_events (
    event_id                  BIGSERIAL PRIMARY KEY,
    run_id                    UUID NOT NULL
                              REFERENCES app_audit.pricing_runs(run_id)
                              ON DELETE CASCADE,
    step_order                INTEGER NOT NULL,
    step_name                 VARCHAR(80) NOT NULL,
    actor                     VARCHAR(40) NOT NULL,
    status                    VARCHAR(24) NOT NULL,
    message                   TEXT NOT NULL,
    details_json              JSONB,
    duration_ms               INTEGER,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_events_run_id_step
    ON app_audit.pricing_audit_events (run_id, step_order);
