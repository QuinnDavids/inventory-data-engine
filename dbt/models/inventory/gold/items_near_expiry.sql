{# Batches with stock on hand that expire within expiry_window_days of the as-of date, or already have. #}
select
    s.business_id,
    s.product_key,
    s.batch_key,
    s.batch_no,
    b.expiry_date,
    s.as_of_date,
    {{ days_between('s.as_of_date', 'b.expiry_date') }} as days_to_expiry,
    s.calculated_qty as qty_on_hand,
    case when b.expiry_date < s.as_of_date then 'expired' else 'near_expiry' end as status
from {{ ref('stock_on_hand') }} s
join {{ ref('dim_batch') }} b on b.batch_key = s.batch_key
where s.calculated_qty > 0
  and b.expiry_date <= {{ add_days('s.as_of_date', var('expiry_window_days')) }}
