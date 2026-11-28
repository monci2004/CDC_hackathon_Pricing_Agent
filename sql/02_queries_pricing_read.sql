-- ============================================================================
-- 02_queries_pricing_read.sql
-- Cas d'usage #3 — Requêtes de lecture du schéma PRICING (LECTURE SEULE)
-- ============================================================================
-- NOTATIONS PROVISOIRES À ADAPTER APRÈS EXÉCUTION DE 01_inspect_pricing_schema.sql :
--   <PRICING_SCHEMA>       : 'PRICING' (vérifier la casse exacte : pricing ou "PRICING")
--   <TABLE_OBLIGATIONS>    : ex. obligations_marche / market_bonds / bonds
--   <TABLE_COURBE_SWAP>    : ex. courbe_swap_eur6m / swap_curve_eur6m
--   <COL_DATE_OBS>         : ex. date_observation / as_of_date
--   <COL_ISIN>             : ex. isin
--   <COL_EMETTEUR>         : ex. emetteur / issuer
--   <COL_SECTEUR>          : ex. secteur / sector
--   <COL_RATING>           : ex. rating / notation
--   <COL_SENIORITE>        : ex. seniorite / seniority_rank
--   <COL_DEVISE>           : ex. devise / currency
--   <COL_DATE_MATURITE>    : ex. date_maturite / maturity_date
--   <COL_MATURITE_ANS>     : ex. maturite_annees / tenor_years
--   <COL_COUPON>           : ex. coupon / coupon_rate
--   <COL_TYPE_TAUX>        : ex. type_taux / coupon_type
--   <COL_CALL_TYPE>        : ex. type_call / call_structure
--   <COL_LABEL_ESG>        : ex. label_esg / is_esg
--   <COL_Z_SPREAD>         : ex. z_spread / z_spread_bps
--   <COL_YIELD>            : ex. yield / ytm
--   <COL_BID_ASK>          : ex. bid_ask_spread / liquidite
--   <COL_TAUX_SWAP>        : ex. taux_swap / swap_rate
--
-- RÈGLE ANTI-RÉINITIALISATION AVANT PITCH :
--   Aucune date ni aucun ID n'est codé en dur. Tous les filtres sont passés
--   en paramètres nommés (%(param)s pour psycopg2/SQLAlchemy).
-- ============================================================================


-- ----------------------------------------------------------------------------
-- REQUÊTE 2.1 : Découvrir dynamiquement les dates d'observation disponibles
-- ----------------------------------------------------------------------------
-- Permet d'alimenter automatiquement le sélecteur des "2 dates d'observation"
-- même après la réinitialisation des données avant le pitch.
SELECT DISTINCT
    <COL_DATE_OBS> AS date_observation,
    COUNT(*)       AS nb_obligations
FROM <PRICING_SCHEMA>.<TABLE_OBLIGATIONS>
GROUP BY <COL_DATE_OBS>
ORDER BY <COL_DATE_OBS> ASC;


-- ----------------------------------------------------------------------------
-- REQUÊTE 2.2 : Extraire la courbe swap EUR 6M pour une date d'observation
-- ----------------------------------------------------------------------------
-- Utilisée par pricing/swap_curve.py pour interpoler le taux sans risque
-- correspondant à la maturité de l'obligation cible.
SELECT
    <COL_DATE_OBS>     AS date_observation,
    <COL_MATURITE_ANS> AS maturite_annees,
    <COL_TAUX_SWAP>    AS taux_swap_pct
FROM <PRICING_SCHEMA>.<TABLE_COURBE_SWAP>
WHERE <COL_DATE_OBS> = %(date_observation)s
  AND <COL_TAUX_SWAP> IS NOT NULL
ORDER BY <COL_MATURITE_ANS> ASC;


-- ----------------------------------------------------------------------------
-- REQUÊTE 2.3 : Extraire l'univers des obligations comparables candidates
--               à une date d'observation donnée (pré-filtrage frugal)
-- ----------------------------------------------------------------------------
-- On filtre déjà en SQL sur la date d'observation, la devise (EUR par défaut)
-- et la présence d'un Z-spread exploitable afin d'éviter de transférer des
-- lignes inutiles et de rester sous le timeout réseau.
SELECT
    <COL_ISIN>          AS isin,
    <COL_DATE_OBS>      AS date_observation,
    <COL_EMETTEUR>      AS emetteur,
    <COL_SECTEUR>       AS secteur,
    <COL_RATING>        AS rating,
    <COL_SENIORITE>     AS seniorite,
    <COL_DEVISE>        AS devise,
    <COL_DATE_MATURITE> AS date_maturite,
    <COL_MATURITE_ANS>  AS maturite_annees,
    <COL_COUPON>        AS coupon_pct,
    <COL_TYPE_TAUX>     AS type_taux,
    <COL_CALL_TYPE>     AS type_call,
    <COL_LABEL_ESG>     AS label_esg,
    <COL_Z_SPREAD>      AS z_spread_bps,
    <COL_YIELD>         AS yield_pct,
    <COL_BID_ASK>       AS bid_ask_spread_bps
FROM <PRICING_SCHEMA>.<TABLE_OBLIGATIONS>
WHERE <COL_DATE_OBS> = %(date_observation)s
  AND UPPER(<COL_DEVISE>) = UPPER(%(devise)s)
  AND <COL_Z_SPREAD> IS NOT NULL
ORDER BY <COL_EMETTEUR>, <COL_MATURITE_ANS>;


-- ----------------------------------------------------------------------------
-- REQUÊTE 2.4 : Points de courbe propres à l'émetteur cible (Cas simple)
-- ----------------------------------------------------------------------------
-- Permet de vérifier rapidement si l'émetteur dispose déjà d'une courbe
-- fournie sur le marché secondaire (plusieurs maturités sur le même rang).
SELECT
    <COL_ISIN>         AS isin,
    <COL_EMETTEUR>     AS emetteur,
    <COL_SENIORITE>    AS seniorite,
    <COL_RATING>       AS rating,
    <COL_MATURITE_ANS> AS maturite_annees,
    <COL_Z_SPREAD>     AS z_spread_bps,
    <COL_YIELD>        AS yield_pct,
    <COL_CALL_TYPE>    AS type_call,
    <COL_LABEL_ESG>    AS label_esg
FROM <PRICING_SCHEMA>.<TABLE_OBLIGATIONS>
WHERE <COL_DATE_OBS> = %(date_observation)s
  AND UPPER(<COL_DEVISE>) = UPPER(%(devise)s)
  AND UPPER(<COL_EMETTEUR>) = UPPER(%(emetteur)s)
  AND <COL_Z_SPREAD> IS NOT NULL
ORDER BY <COL_MATURITE_ANS> ASC;


-- ----------------------------------------------------------------------------
-- REQUÊTE 2.5 : Diagnostic de couverture marché (aide au choix Simple /
--               Intermédiaire / Complexe avant le pricing)
-- ----------------------------------------------------------------------------
SELECT
    COUNT(*) FILTER (WHERE UPPER(<COL_EMETTEUR>) = UPPER(%(emetteur)s)) AS nb_meme_emetteur,
    COUNT(*) FILTER (WHERE UPPER(<COL_SECTEUR>)  = UPPER(%(secteur)s))  AS nb_meme_secteur,
    COUNT(*) FILTER (WHERE UPPER(<COL_RATING>)   = UPPER(%(rating)s))   AS nb_meme_rating,
    COUNT(*)                                                            AS nb_total_devise
FROM <PRICING_SCHEMA>.<TABLE_OBLIGATIONS>
WHERE <COL_DATE_OBS> = %(date_observation)s
  AND UPPER(<COL_DEVISE>) = UPPER(%(devise)s)
  AND <COL_Z_SPREAD> IS NOT NULL;
