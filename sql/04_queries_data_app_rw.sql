-- ============================================================================
-- 04_queries_data_app_rw.sql
-- Cas d'usage #3 — Modèles de requêtes d'écriture et de consultation
--                  dans le schéma d'audit privé `app_audit`
-- ============================================================================
-- Ces requêtes seront utilisées par le workflow Python (Étape 4) et
-- l'interface Streamlit (Étape 6) pour sauvegarder un pricing, recharger
-- l'historique et comparer deux dates d'observation.
-- ============================================================================


-- ----------------------------------------------------------------------------
-- REQUÊTE 4.1 : Enregistrer un run de pricing complet
-- ----------------------------------------------------------------------------
INSERT INTO <DATA_APP_SCHEMA>.pricing_runs (
    run_id,
    date_observation,
    data_source_mode,
    demande_utilisateur_brute,
    emetteur,
    secteur,
    rating,
    seniorite,
    devise,
    maturite_annees,
    type_taux,
    type_call,
    label_esg,
    caracteristiques_json,
    niveau_complexite,
    methode_retenue,
    nb_comparables_retenus,
    z_spread_estime_bps,
    z_spread_ic_bas_bps,
    z_spread_ic_haut_bps,
    taux_swap_eur6m_pct,
    yield_estime_pct,
    explication_methodologie,
    verdict_contradictoire,
    alertes_contradictoires,
    resilience_max_ecart_bps,
    llm_modele,
    llm_tokens_entree,
    llm_tokens_sortie,
    mcp_appels_nb,
    duree_totale_ms,
    audit_mail_destinataire,
    audit_mail_statut,
    audit_mail_envoye_at
) VALUES (
    %(run_id)s,
    %(date_observation)s,
    %(data_source_mode)s,
    %(demande_utilisateur_brute)s,
    %(emetteur)s,
    %(secteur)s,
    %(rating)s,
    %(seniorite)s,
    %(devise)s,
    %(maturite_annees)s,
    %(type_taux)s,
    %(type_call)s,
    %(label_esg)s,
    %(caracteristiques_json)s::jsonb,
    %(niveau_complexite)s,
    %(methode_retenue)s,
    %(nb_comparables_retenus)s,
    %(z_spread_estime_bps)s,
    %(z_spread_ic_bas_bps)s,
    %(z_spread_ic_haut_bps)s,
    %(taux_swap_eur6m_pct)s,
    %(yield_estime_pct)s,
    %(explication_methodologie)s,
    %(verdict_contradictoire)s,
    %(alertes_contradictoires)s::jsonb,
    %(resilience_max_ecart_bps)s,
    %(llm_modele)s,
    %(llm_tokens_entree)s,
    %(llm_tokens_sortie)s,
    %(mcp_appels_nb)s,
    %(duree_totale_ms)s,
    %(audit_mail_destinataire)s,
    %(audit_mail_statut)s,
    %(audit_mail_envoye_at)s
);


-- ----------------------------------------------------------------------------
-- REQUÊTE 4.2 : Enregistrer une obligation du panel comparable (détail)
-- ----------------------------------------------------------------------------
INSERT INTO <DATA_APP_SCHEMA>.pricing_panel_details (
    run_id,
    isin,
    emetteur,
    secteur,
    rating,
    seniorite,
    maturite_annees,
    type_call,
    label_esg,
    z_spread_bps,
    yield_pct,
    retenue_dans_panel,
    score_similarite,
    poids_pricing,
    motif_selection_exclusion
) VALUES (
    %(run_id)s,
    %(isin)s,
    %(emetteur)s,
    %(secteur)s,
    %(rating)s,
    %(seniorite)s,
    %(maturite_annees)s,
    %(type_call)s,
    %(label_esg)s,
    %(z_spread_bps)s,
    %(yield_pct)s,
    %(retenue_dans_panel)s,
    %(score_similarite)s,
    %(poids_pricing)s,
    %(motif_selection_exclusion)s
);


-- ----------------------------------------------------------------------------
-- REQUÊTE 4.3 : Enregistrer une étape du journal d'audit pas à pas
-- ----------------------------------------------------------------------------
INSERT INTO <DATA_APP_SCHEMA>.pricing_audit_events (
    run_id,
    step_order,
    step_name,
    actor,
    status,
    message,
    details_json,
    duration_ms
) VALUES (
    %(run_id)s,
    %(step_order)s,
    %(step_name)s,
    %(actor)s,
    %(status)s,
    %(message)s,
    %(details_json)s::jsonb,
    %(duration_ms)s
);


-- ----------------------------------------------------------------------------
-- REQUÊTE 4.4 : Comparer les derniers pricings d'un même émetteur sur les
--               deux dates d'observation (vue synthèse jury / Streamlit)
-- ----------------------------------------------------------------------------
WITH derniers_runs AS (
    SELECT
        r.*,
        ROW_NUMBER() OVER (
            PARTITION BY r.emetteur, r.maturite_annees, r.date_observation
            ORDER BY r.created_at DESC
        ) AS rang_recent
    FROM <DATA_APP_SCHEMA>.pricing_runs r
    WHERE UPPER(r.emetteur) = UPPER(%(emetteur)s)
)
SELECT
    run_id,
    date_observation,
    emetteur,
    maturite_annees,
    niveau_complexite,
    z_spread_estime_bps,
    taux_swap_eur6m_pct,
    yield_estime_pct,
    nb_comparables_retenus,
    verdict_contradictoire,
    audit_mail_statut,
    (llm_tokens_entree + llm_tokens_sortie) AS total_tokens
FROM derniers_runs
WHERE rang_recent = 1
ORDER BY date_observation ASC;


-- ----------------------------------------------------------------------------
-- REQUÊTE 4.5 : Reconstituer la piste d'audit complète d'un run précis
-- ----------------------------------------------------------------------------
SELECT
    e.step_order,
    e.step_name,
    e.actor,
    e.status,
    e.message,
    e.duration_ms,
    e.created_at
FROM <DATA_APP_SCHEMA>.pricing_audit_events e
WHERE e.run_id = %(run_id)s
ORDER BY e.step_order ASC;
