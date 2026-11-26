{# Stock on hand rebuilt a second way: every movement up to the as-of date, less those up to the last count date,
   plus the last count. Must equal the model. Catches double counting and missed movements. #}
select s.business_id, s.product_key, s.batch_no, s.calculated_qty, chk.qty as rebuilt_qty
from {{ ref('stock_on_hand') }} s
join (
    select
        k.business_id, k.product_key, k.batch_no,
        coalesce(sum(case when m.movement_date <= a.as_of_date then m.qty_base_unit end), 0)
          - coalesce(sum(case when m.movement_date <= coalesce(k.last_count_date, date '0001-01-01') then m.qty_base_unit end), 0)
          + coalesce(k.last_count_qty, 0) as qty
    from {{ ref('stock_on_hand') }} k
    join {{ ref('int_as_of') }} a on a.business_id = k.business_id
    left join {{ ref('fct_stock_movement') }} m
        on m.business_id = k.business_id and m.product_key = k.product_key and m.batch_no = k.batch_no
    group by k.business_id, k.product_key, k.batch_no, k.last_count_date, k.last_count_qty
) chk using (business_id, product_key, batch_no)
where abs(s.calculated_qty - chk.qty) > 1e-9
