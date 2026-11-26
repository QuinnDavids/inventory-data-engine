{# Products running out: out of stock, or fewer than low_stock_cover_days of sales left at the pace of the last
   sales_window_days. There is no reorder level in the files, so none is invented. A product with no sales in
   the window is not listed (it is not running out, it is not moving). #}
with soh as (
    select business_id, product_key, any_value(as_of_date) as as_of_date, sum(calculated_qty) as qty_on_hand
    from {{ ref('stock_on_hand') }}
    group by business_id, product_key
),
pace as (
    select
        s.business_id, s.product_key,
        -sum(m.qty_base_unit) as sold_in_window
    from soh s
    join {{ ref('fct_stock_movement') }} m
        on m.business_id = s.business_id and m.product_key = s.product_key and m.movement_type = 'sale'
       and m.movement_date > {{ add_days('s.as_of_date', -var('sales_window_days')) }}
       and m.movement_date <= s.as_of_date
    group by s.business_id, s.product_key
)
select
    s.business_id,
    s.product_key,
    s.as_of_date,
    s.qty_on_hand,
    p.sold_in_window,
    p.sold_in_window / {{ var('sales_window_days') }}.0 as avg_daily_sales,
    case when s.qty_on_hand > 0 then s.qty_on_hand / (p.sold_in_window / {{ var('sales_window_days') }}.0) end as days_of_cover,
    case when s.qty_on_hand <= 0 then 'out_of_stock' else 'low' end as status
from soh s
join pace p using (business_id, product_key)
where p.sold_in_window > 0
  and (s.qty_on_hand <= 0
       or s.qty_on_hand / (p.sold_in_window / {{ var('sales_window_days') }}.0) < {{ var('low_stock_cover_days') }})
