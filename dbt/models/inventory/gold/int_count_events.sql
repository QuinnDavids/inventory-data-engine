{# A physical count of one product (and batch) on one date, added up over the locations counted that day. #}
select
    business_id,
    product_key,
    batch_no,
    count_date,
    sum(qty_base_unit) as counted_qty,
    count(*) as lines_counted
from {{ ref('fct_stock_count') }}
group by business_id, product_key, batch_no, count_date
