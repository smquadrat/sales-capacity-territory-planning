-- =============================================================================
-- 02_pql_scoring.sql
-- Product-qualified lead (PQL) scoring for the product-led universe
-- (PLG_Self_Serve and AI_Native accounts that configured SSO or an API key).
--
-- Question answered: which usage signals predict faster, larger deals? How
-- many of the strongest accounts have no AE working them?
--
-- PQL score (0-100), additive and readable by a rep:
--   Developer breadth, latest weekly_active_devs        max 35
--       >= 10 -> 35 | >= 5 -> 30 | >= 3 -> 25 | >= 1 -> 10
--   API momentum, week-over-week api_calls growth        max 35
--       >= 100% -> 35 | >= 50% -> 30 | >= 20% -> 15 | > 0% -> 5
--   AI-native fit, accounts.is_ai_native                 max 30
--
-- Tier 1 (>= 85) is reachable only when all three PQL gates hold:
-- AI-native, >= 3 weekly active devs and >= 50% WoW API growth.
-- Tier 2 is 50-84. Tier 3 is below 50.
--
-- Reads from int_account_funnel (sql/intermediate).
-- =============================================================================

-- name: pql_scores
CREATE OR REPLACE TEMP VIEW pql_scores AS
WITH universe AS (
    SELECT
        account_id,
        company_domain,
        segment,
        region,
        signup_date,
        is_ai_native,
        owner_rep_id,
        is_unassigned,
        days_since_signup,
        weekly_active_devs,
        api_calls_7d,
        api_calls_prev_7d,
        wow_api_growth,
        s5_paid                                                 AS is_converted,
        won_acv_usd                                             AS acv_usd,
        won_cycle_days                                          AS sales_cycle_days
    FROM int_account_funnel
    WHERE segment IN ('PLG_Self_Serve', 'AI_Native')
      AND s3_sso_api_key
),
scored AS (
    SELECT
        *,
        CASE
            WHEN weekly_active_devs >= 10 THEN 35
            WHEN weekly_active_devs >= 5  THEN 30
            WHEN weekly_active_devs >= 3  THEN 25
            WHEN weekly_active_devs >= 1  THEN 10
            ELSE 0
        END                                                     AS pts_dev_breadth,
        CASE
            WHEN wow_api_growth >= 1.00 THEN 35
            WHEN wow_api_growth >= 0.50 THEN 30
            WHEN wow_api_growth >= 0.20 THEN 15
            WHEN wow_api_growth >  0.00 THEN 5
            ELSE 0
        END                                                     AS pts_api_momentum,
        CASE WHEN is_ai_native THEN 30 ELSE 0 END               AS pts_ai_fit
    FROM universe
)
SELECT
    *,
    pts_dev_breadth + pts_api_momentum + pts_ai_fit             AS pql_score,
    CASE
        WHEN pts_dev_breadth + pts_api_momentum + pts_ai_fit >= 85 THEN 'Tier 1'
        WHEN pts_dev_breadth + pts_api_momentum + pts_ai_fit >= 50 THEN 'Tier 2'
        ELSE 'Tier 3'
    END                                                         AS pql_tier,
    ROUND(PERCENT_RANK() OVER (
        ORDER BY pts_dev_breadth + pts_api_momentum + pts_ai_fit, wow_api_growth
    ), 4)                                                       AS score_percentile,
    (is_ai_native AND weekly_active_devs >= 3 AND wow_api_growth >= 0.50) AS meets_pql_gates
FROM scored;

-- name: tier_lift
-- Empirical lift by tier. Baseline is the pooled non-PQL population (Tier 2
-- and Tier 3). Velocity lift is baseline median days / tier median days, so
-- higher means faster.
WITH non_pql AS (
    SELECT
        AVG(CAST(is_converted AS DOUBLE)) AS conversion_rate,
        MEDIAN(acv_usd)                   AS median_acv_usd,
        MEDIAN(sales_cycle_days)          AS median_days_to_close
    FROM pql_scores
    WHERE pql_tier <> 'Tier 1'
),
by_tier AS (
    SELECT
        pql_tier,
        COUNT(*)                                AS accounts,
        COUNT_IF(is_converted)                  AS converted_accounts,
        COUNT_IF(is_unassigned)                 AS unassigned_accounts,
        AVG(CAST(is_converted AS DOUBLE))       AS conversion_rate,
        MEDIAN(acv_usd)                         AS median_acv_usd,
        MEDIAN(sales_cycle_days)                AS median_days_to_close
    FROM pql_scores
    GROUP BY pql_tier
)
SELECT
    t.pql_tier,
    t.accounts,
    t.converted_accounts,
    t.unassigned_accounts,
    ROUND(t.unassigned_accounts / NULLIF(t.accounts, 0), 4)              AS unassigned_share,
    ROUND(t.conversion_rate, 4)                                          AS conversion_rate,
    ROUND(t.median_acv_usd, 0)                                           AS median_acv_usd,
    t.median_days_to_close,
    ROUND(t.conversion_rate / NULLIF(n.conversion_rate, 0), 2)           AS conversion_lift_vs_non_pql,
    ROUND(t.median_acv_usd / NULLIF(n.median_acv_usd, 0), 2)             AS acv_lift_vs_non_pql,
    ROUND(n.median_days_to_close / NULLIF(t.median_days_to_close, 0), 2) AS velocity_lift_vs_non_pql
FROM by_tier AS t
CROSS JOIN non_pql AS n
ORDER BY t.pql_tier;

-- name: tier1_routing_split
-- Tier 1 outcomes by ownership. The gap between the two rows is the value of
-- routing a Tier 1 account to an AE instead of leaving it in nurture.
SELECT
    CASE WHEN is_unassigned THEN 'Unassigned (self-serve nurture)' ELSE 'AE-owned' END AS ownership,
    COUNT(*)                                                             AS accounts,
    ROUND(COUNT(*) / NULLIF(SUM(COUNT(*)) OVER (), 0), 4)                AS share_of_tier1,
    ROUND(AVG(CAST(is_converted AS DOUBLE)), 4)                          AS conversion_rate,
    ROUND(MEDIAN(acv_usd), 0)                                            AS median_acv_usd,
    MEDIAN(sales_cycle_days)                                             AS median_days_to_close
FROM pql_scores
WHERE pql_tier = 'Tier 1'
GROUP BY ALL
ORDER BY ownership;

-- name: unassigned_tier1_queue
-- Routing queue: Tier 1 AI accounts with no owner that have not converted.
SELECT
    ROW_NUMBER() OVER (
        ORDER BY pql_score DESC, wow_api_growth DESC, api_calls_7d DESC, account_id
    )                                                AS queue_rank,
    account_id,
    company_domain,
    segment,
    region,
    signup_date,
    days_since_signup,
    weekly_active_devs,
    api_calls_7d,
    api_calls_prev_7d,
    ROUND(wow_api_growth, 4)                         AS wow_api_growth,
    pql_score,
    score_percentile
FROM pql_scores
WHERE pql_tier = 'Tier 1'
  AND is_unassigned
  AND NOT is_converted
ORDER BY queue_rank;

-- name: unassigned_tier1_by_region
-- Queue size by region. Accounts activated in the trailing 180 days are the
-- routable flow the capacity optimizer can assign this quarter.
SELECT
    region,
    COUNT(*)                                         AS queue_accounts,
    COUNT_IF(days_since_signup <= 180)               AS routable_last_180d,
    ROUND(AVG(pql_score), 1)                         AS avg_pql_score
FROM pql_scores
WHERE pql_tier = 'Tier 1'
  AND is_unassigned
  AND NOT is_converted
GROUP BY region
ORDER BY region;

-- name: threshold_curve
-- Routing policy curve. For each candidate score cutoff: how many accounts
-- would be routed, what share of them convert (precision), what share of all
-- converters they capture (recall) and expected ARR per routed account.
-- Cumulative sums run from the highest score down.
WITH by_score AS (
    SELECT
        pql_score,
        COUNT(*)                                                 AS accounts,
        COUNT_IF(is_converted)                                   AS converters,
        COUNT_IF(is_unassigned AND NOT is_converted)             AS unassigned_open,
        COUNT_IF(is_unassigned AND NOT is_converted AND days_since_signup <= 180) AS unassigned_open_180d,
        SUM(COALESCE(acv_usd, 0))                                AS won_acv
    FROM pql_scores
    GROUP BY pql_score
),
cumulative AS (
    SELECT
        pql_score                                                AS score_cutoff,
        SUM(accounts)        OVER w                              AS routed_accounts,
        SUM(converters)      OVER w                              AS routed_converters,
        SUM(unassigned_open) OVER w                              AS unassigned_open,
        SUM(unassigned_open_180d) OVER w                         AS unassigned_open_180d,
        SUM(won_acv)         OVER w                              AS routed_won_acv,
        SUM(converters)      OVER ()                             AS total_converters
    FROM by_score
    WINDOW w AS (ORDER BY pql_score DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
)
SELECT
    score_cutoff,
    routed_accounts,
    unassigned_open,
    unassigned_open_180d,
    ROUND(routed_converters / NULLIF(routed_accounts, 0), 4)     AS precision,
    ROUND(routed_converters / NULLIF(total_converters, 0), 4)    AS recall,
    ROUND(routed_won_acv / NULLIF(routed_accounts, 0), 0)        AS expected_arr_per_account
FROM cumulative
ORDER BY score_cutoff DESC;

-- name: decoy_signal_check
-- Candidate signal: raw API volume (top quartile of api_calls_7d). Tested on
-- non-PQL accounts only, so the PQL gates cannot explain any lift. A real
-- signal shows lift both pooled and within each segment. A confounded one
-- shows pooled lift that vanishes within segment.
WITH non_pql AS (
    SELECT
        *,
        api_calls_7d >= QUANTILE_CONT(api_calls_7d, 0.75) OVER ()  AS high_volume
    FROM pql_scores
    WHERE pql_tier <> 'Tier 1'
),
rates AS (
    SELECT
        'Pooled' AS scope,
        AVG(CASE WHEN high_volume     THEN CAST(is_converted AS DOUBLE) END) AS conv_high,
        AVG(CASE WHEN NOT high_volume THEN CAST(is_converted AS DOUBLE) END) AS conv_rest,
        COUNT_IF(high_volume)                                     AS n_high,
        COUNT_IF(NOT high_volume)                                 AS n_rest
    FROM non_pql
    UNION ALL
    SELECT
        segment,
        AVG(CASE WHEN high_volume     THEN CAST(is_converted AS DOUBLE) END),
        AVG(CASE WHEN NOT high_volume THEN CAST(is_converted AS DOUBLE) END),
        COUNT_IF(high_volume),
        COUNT_IF(NOT high_volume)
    FROM non_pql
    GROUP BY segment
)
SELECT
    scope,
    n_high,
    n_rest,
    ROUND(conv_high, 4)                                          AS conversion_high_volume,
    ROUND(conv_rest, 4)                                          AS conversion_rest,
    ROUND(conv_high / NULLIF(conv_rest, 0), 2)                   AS lift,
    -- Pooled two-proportion z. The signal earns a place in the score only if some
    -- segment shows a positive lift at z >= 2.58 (p < 0.01, two-sided).
    ROUND(
        (conv_high - conv_rest) / NULLIF(SQRT(
            ((conv_high * n_high + conv_rest * n_rest) / NULLIF(n_high + n_rest, 0))
            * (1 - (conv_high * n_high + conv_rest * n_rest) / NULLIF(n_high + n_rest, 0))
            * (1.0 / NULLIF(n_high, 0) + 1.0 / NULLIF(n_rest, 0))
        ), 0),
    2)                                                           AS z_score
FROM rates
ORDER BY scope = 'Pooled' DESC, scope;
