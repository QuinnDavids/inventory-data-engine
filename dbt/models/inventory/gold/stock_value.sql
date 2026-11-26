{# Stock on hand priced at the latest cost on or before the as-of date: the price list first, else the last
   purchase. basis says which. Negative stock is valued as it is (and flagged), not hidden. #}
with list_cost as (
    select s.business_id, s.product_key, s.batch_no, pl.cost_price, pl.selling_price
    from {{ ref('stock_on_hand') }} s
    left join {{ ref('int_price_list') }} pl
        on pl.product_key = s.product_key and s.as_of_date >= pl.effective_date
    where true
    qualify row_number() over (
        partition by s.business_id, s.product_key, s.batch_no order by pl.effective_date desc
    ) = 1
),
purchase_cost as (
    select s.business_id, s.product_key, s.batch_no, pc.unit_cost
    from {{ ref('stock_on_hand') }} s
    left join {{ ref('int_purchase_cost') }} pc
        on pc.product_key = s.product_key and s.as_of_date >= pc.purchase_date
    where true
    qualify row_number() over (
        partition by s.business_id, s.product_key, s.batch_no order by pc.purchase_date desc
    ) = 1
)
select
    s.business_id,
    s.product_key,
    s.batch_key,
    s.batch_no,
    s.as_of_date,
    s.calculated_qty,
    coalesce(pl.cost_price, pc.unit_cost) as unit_cost,
    case when pl.cost_price is not null then 'price_list'
         when pc.unit_cost is not null then 'last_purchase'
         else 'no_cost' end as cost_basis,
    s.calculated_qty * coalesce(pl.cost_price, pc.unit_cost) as cost_value,
    pl.selling_price as unit_selling_price,
    s.calculated_qty * pl.selling_price as retail_value,
    s.negative_stock
from {{ ref('stock_on_hand') }} s
left join list_cost pl on pl.business_id = s.business_id and pl.product_key = s.product_key and pl.batch_no = s.batch_no
left join purchase_cost pc on pc.business_id = s.business_id and pc.product_key = s.product_key and pc.batch_no = s.batch_no
