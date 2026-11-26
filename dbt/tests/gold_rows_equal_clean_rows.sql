{# Nothing lost or added between clean and gold: row counts per business must be equal. #}
with clean as (
    select business_id, 'stock_movement' as t, count(*) as n from {{ source('clean', 'stock_movement') }} where {{ in_businesses() }} group by 1
    union all
    select business_id, 'stock_count', count(*) from {{ source('clean', 'stock_count') }} where {{ in_businesses() }} group by 1
    union all
    select business_id, 'price_history', count(*) from {{ source('clean', 'price_history') }} where {{ in_businesses() }} group by 1
),
gold as (
    select business_id, 'stock_movement' as t, count(*) as n from {{ ref('fct_stock_movement') }} group by 1
    union all
    select business_id, 'stock_count', count(*) from {{ ref('fct_stock_count') }} group by 1
    union all
    select business_id, 'price_history', count(*) from {{ ref('stg_price_history') }} group by 1
)
select coalesce(c.business_id, g.business_id) as business_id, coalesce(c.t, g.t) as tbl, c.n as clean_rows, g.n as gold_rows
from clean c full join gold g on c.business_id = g.business_id and c.t = g.t
where c.n is distinct from g.n
