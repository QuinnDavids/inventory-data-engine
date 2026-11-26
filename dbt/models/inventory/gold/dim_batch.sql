{# One row per (business, product, batch number). Expiry comes from any row that carries it;
   expiry_values > 1 means two rows disagree, and a dbt test fails on that. #}
with seen as (
    select business_id, product_key, variant_id, batch_no, expiry_date from {{ ref('stg_stock_movement') }}
    union all
    select business_id, product_key, variant_id, batch_no, expiry_date from {{ ref('stg_stock_count') }}
)
select
    product_key || '|' || batch_no as batch_key,
    business_id,
    product_key,
    variant_id,
    batch_no,
    max(expiry_date) as expiry_date,
    count(distinct expiry_date) as expiry_values
from seen
where batch_no <> ''
group by business_id, product_key, variant_id, batch_no
