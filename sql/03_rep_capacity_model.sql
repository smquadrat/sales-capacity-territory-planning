-- =============================================================================
-- 03_rep_capacity_model.sql
-- Rep and pod capacity model for the current quarter.
--
-- Question answered: which territory pods have too little pipeline for their
-- quota? Which carry more open opps than their reps can work?
--
-- Definitions
--   open pipeline     ACV of opps in Prospecting / Discovery / Security_Review
--   remaining quota   quarterly quota minus Closed_Won ACV closed QTD
--   coverage          open pipeline / remaining quota
--   win rate          Closed_Won / (Closed_Won + Closed_Lost), trailing 365 days
--   opp load          open opps / max_active_opps_capacity
--   whitespace        owned, activated accounts (Step 3 or later) that signed
--                     up in the trailing 180 days and have no opportunity
--
-- Pod status: STARVED (< 2.5x), BALANCED (2.5x-4.5x), OVER_ALLOCATED (> 4.5x), QUOTA_MET (no quota left)
-- =============================================================================

-- name: rep_capacity_base
CREATE OR REPLACE TEMP VIEW rep_capacity_base AS
WITH open_pipe AS (
    SELECT
        rep_id,
        COUNT(*)                                                 AS open_opps,
        SUM(acv_usd)                                             AS open_pipeline_usd,
        AVG(age_days)                                            AS avg_open_age_days,
        COUNT_IF(age_days > 90)                                  AS open_opps_aged_90d
    FROM stg_opportunities
    WHERE is_open
      AND rep_id IS NOT NULL
    GROUP BY rep_id
),
closed AS (
    SELECT
        rep_id,
        COUNT_IF(is_won AND closed_in_ttm)                       AS won_opps_ttm,
        COUNT_IF(is_lost AND closed_in_ttm)                      AS lost_opps_ttm,
        SUM(CASE WHEN is_won AND closed_in_qtd THEN acv_usd ELSE 0 END) AS won_acv_qtd,
        SUM(CASE WHEN is_won AND closed_in_ttm THEN acv_usd ELSE 0 END) AS won_acv_ttm
    FROM stg_opportunities
    WHERE (is_won OR is_lost)
      AND rep_id IS NOT NULL
    GROUP BY rep_id
)
SELECT
    r.rep_id,
    r.rep_name,
    r.segment_focus,
    r.region,
    r.pod,
    r.ramp_status,
    r.tenure_months,
    r.quarterly_quota_usd,
    r.max_active_opps_capacity,
    COALESCE(op.open_opps, 0)                                                  AS open_opps,
    COALESCE(op.open_pipeline_usd, 0)                                          AS open_pipeline_usd,
    COALESCE(op.open_opps_aged_90d, 0)                                         AS open_opps_aged_90d,
    op.avg_open_age_days,
    COALESCE(c.won_opps_ttm, 0)                                                AS won_opps_ttm,
    COALESCE(c.lost_opps_ttm, 0)                                               AS lost_opps_ttm,
    COALESCE(c.won_acv_qtd, 0)                                                 AS won_acv_qtd,
    COALESCE(c.won_acv_ttm, 0)                                                 AS won_acv_ttm,
    GREATEST(r.quarterly_quota_usd - COALESCE(c.won_acv_qtd, 0), 0)            AS remaining_quota_usd
FROM stg_reps AS r
LEFT JOIN open_pipe AS op ON op.rep_id = r.rep_id
LEFT JOIN closed    AS c  ON c.rep_id  = r.rep_id;

-- name: rep_capacity
-- Rep-level view. PERCENT_RANK places each rep's coverage against all AEs.
SELECT
    rep_id,
    rep_name,
    pod,
    segment_focus,
    region,
    ramp_status,
    quarterly_quota_usd,
    won_acv_qtd,
    remaining_quota_usd,
    open_opps,
    max_active_opps_capacity,
    open_pipeline_usd,
    ROUND(open_pipeline_usd / NULLIF(remaining_quota_usd, 0), 2)               AS pipeline_coverage,
    ROUND(won_opps_ttm / NULLIF(won_opps_ttm + lost_opps_ttm, 0), 4)           AS win_rate_ttm,
    ROUND(open_opps / NULLIF(max_active_opps_capacity, 0), 4)                  AS opp_load_pct,
    ROUND(avg_open_age_days, 1)                                                AS avg_open_age_days,
    ROUND(PERCENT_RANK() OVER (
        ORDER BY open_pipeline_usd / NULLIF(remaining_quota_usd, 0)
    ), 4)                                                                      AS coverage_percentile
FROM rep_capacity_base
ORDER BY pod, rep_id;

-- name: pod_capacity
-- Pod-level roll-up, the input to model/capacity_optimizer.py.
WITH pod_rollup AS (
    SELECT
        segment_focus,
        region,
        pod,
        COUNT(*)                                       AS headcount,
        COUNT_IF(ramp_status = 'Ramped')               AS ramped_headcount,
        COUNT_IF(ramp_status = 'Ramping')              AS ramping_headcount,
        MAX(max_active_opps_capacity)                  AS rated_capacity_per_rep,
        SUM(quarterly_quota_usd)                       AS quarterly_quota_usd,
        SUM(remaining_quota_usd)                       AS remaining_quota_usd,
        SUM(open_opps)                                 AS open_opps,
        SUM(open_pipeline_usd)                         AS open_pipeline_usd,
        SUM(open_opps_aged_90d)                        AS open_opps_aged_90d,
        SUM(won_opps_ttm)                              AS won_opps_ttm,
        SUM(lost_opps_ttm)                             AS lost_opps_ttm,
        SUM(max_active_opps_capacity)                  AS total_opp_capacity,
        SUM(avg_open_age_days * open_opps) / NULLIF(SUM(open_opps), 0) AS avg_open_age_days
    FROM rep_capacity_base
    GROUP BY segment_focus, region, pod
),
pod_acv AS (
    -- Median won ACV per pod, trailing 365 days, AE-owned deals only.
    SELECT
        r.segment_focus,
        r.region,
        MEDIAN(o.acv_usd)                              AS median_won_acv_usd
    FROM stg_opportunities AS o
    JOIN stg_reps AS r ON r.rep_id = o.rep_id
    WHERE o.is_won
      AND o.closed_in_ttm
    GROUP BY r.segment_focus, r.region
),
whitespace AS (
    SELECT
        r.segment_focus,
        r.region,
        COUNT(*)                                       AS whitespace_accounts
    FROM int_account_funnel AS f
    JOIN stg_reps AS r ON r.rep_id = f.owner_rep_id
    WHERE f.days_since_signup <= 180
      AND f.s3_sso_api_key
      AND NOT f.has_opportunity
    GROUP BY r.segment_focus, r.region
),
metrics AS (
    SELECT
        pr.*,
        pa.median_won_acv_usd,
        COALESCE(w.whitespace_accounts, 0)                                     AS whitespace_accounts,
        pr.open_pipeline_usd / NULLIF(pr.remaining_quota_usd, 0)               AS pipeline_coverage,
        pr.won_opps_ttm / NULLIF(pr.won_opps_ttm + pr.lost_opps_ttm, 0)        AS win_rate_ttm,
        pr.open_opps / NULLIF(pr.total_opp_capacity, 0)                        AS opp_load_pct
    FROM pod_rollup AS pr
    LEFT JOIN pod_acv    AS pa USING (segment_focus, region)
    LEFT JOIN whitespace AS w  USING (segment_focus, region)
)
SELECT
    segment_focus,
    region,
    pod,
    headcount,
    ramped_headcount,
    ramping_headcount,
    rated_capacity_per_rep,
    quarterly_quota_usd,
    remaining_quota_usd,
    open_opps,
    open_pipeline_usd,
    open_opps_aged_90d,
    ROUND(avg_open_age_days, 1)                                                AS avg_open_age_days,
    ROUND(pipeline_coverage, 2)                                                AS pipeline_coverage,
    ROUND(win_rate_ttm, 4)                                                     AS win_rate_ttm,
    ROUND(opp_load_pct, 4)                                                     AS opp_load_pct,
    ROUND(median_won_acv_usd, 0)                                               AS median_won_acv_usd,
    whitespace_accounts,
    -- A pod that has already met its quota has no remaining quota, so coverage is undefined.
    -- It gets its own status instead of falling through to OVER_ALLOCATED.
    CASE
        WHEN pipeline_coverage IS NULL THEN 'QUOTA_MET'
        WHEN pipeline_coverage < 2.5  THEN 'STARVED'
        WHEN pipeline_coverage <= 4.5 THEN 'BALANCED'
        ELSE 'OVER_ALLOCATED'
    END                                                                        AS pod_status,
    ROW_NUMBER() OVER (ORDER BY pipeline_coverage)                             AS coverage_rank
FROM metrics
ORDER BY pipeline_coverage;
