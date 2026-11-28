-- ============================================================================
-- 01_inspect_pricing_schema.sql
-- Découverte dynamique du schéma de données de marché (LECTURE SEULE)
-- ============================================================================
-- Commande d'exécution :
--   psql -h <PG_HOST> -U <PG_USER> -d <PG_DATABASE> -f sql/01_inspect_pricing_schema.sql
-- ============================================================================

-- 1. Lister tous les schémas accessibles dans la base
SELECT schema_name
FROM information_schema.schemata
WHERE schema_name NOT IN ('pg_catalog', 'information_schema')
ORDER BY schema_name;

-- 2. Lister toutes les tables et vues du schéma marché
SELECT
    table_schema,
    table_name,
    table_type
FROM information_schema.tables
WHERE LOWER(table_schema) = LOWER('pricing')
ORDER BY table_name;

-- 3. Inspecter toutes les colonnes et types de données du schéma marché
SELECT
    table_name,
    ordinal_position,
    column_name,
    data_type,
    is_nullable
FROM information_schema.columns
WHERE LOWER(table_schema) = LOWER('pricing')
ORDER BY table_name, ordinal_position;

-- 4. Vérifier les volumes estimés par table
SELECT
    schemaname AS table_schema,
    relname    AS table_name,
    n_live_tup AS nb_lignes_estime
FROM pg_stat_user_tables
WHERE LOWER(schemaname) = LOWER('pricing')
ORDER BY relname;
