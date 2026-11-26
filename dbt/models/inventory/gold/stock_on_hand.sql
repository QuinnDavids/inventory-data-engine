{# Stock on hand = the last physical count + the movements since that count. Calculated, never typed in.
   A count is the end-of-day position: movements dated on the count date are already in it.
   No count for a product/batch: the movements alone (basis = movements_only).
   Grain: business x product x batch (batch_no is '' for products tracked without batches). #}
with keys as (
    select distinct business_id, product_key, batch_no from {{ ref('fct_stock_movement') }}
    union distinct
    select distinct business_id, product_key, batch_no from {{ ref('fct_stock_count') }}
),
last_count as (
    select e.business_id, e.product_key, e.batch_no, e.count_date, e.counted_qty
    from {{ ref('int_count_events') }} e
    join {{ ref('int_as_of') }} a on a.business_id = e.business_id and e.count_date <= a.as_of_date
    where true
    qualify row_number() over (partition by e.business_id, e.product_key, e.batch_no order by e.count_date desc) = 1
),
since as (
    select
        k.business_id, k.product_key, k.batch_no,
        coalesce(sum(m.qty_base_unit), 0) as movements_since_qty,
        count(m.movement_id) as movements_since_rows
    from keys k
    join {{ ref('int_as_of') }} a on a.business_id = k.business_id
    left join last_count l on l.business_id = k.business_id and l.product_key = k.product_key and l.batch_no = k.batch_no
    left join {{ ref('fct_stock_movement') }} m
        on m.business_id = k.business_id and m.product_key = k.product_key and m.batch_no = k.batch_no
       and m.movement_date > coalesce(l.count_date, date '0001-01-01')
       and m.movement_date <= a.as_of_date
    group by k.business_id, k.product_key, k.batch_no
)
select
    k.business_id,
    k.product_key,
    case when k.batch_no <> '' then k.product_key || '|' || k.batch_no end as batch_key,
    k.batch_no,
    a.as_of_date,
    l.count_date as last_count_date,
    l.counted_qty as last_count_qty,
    s.movements_since_qty,
    s.movements_since_rows,
    coalesce(l.counted_qty, 0) + s.movements_since_qty as calculated_qty,
    case when l.count_date is null then 'movements_only' else 'count_plus_movements' end as basis,
    {{ days_between('l.count_date', 'a.as_of_date') }} as days_since_count,
    coalesce(l.counted_qty, 0) + s.movements_since_qty < 0 as negative_stock
from keys k
join {{ ref('int_as_of') }} a on a.business_id = k.business_id
left join last_count l on l.business_id = k.business_id and l.product_key = k.product_key and l.batch_no = k.batch_no
join since s on s.business_id = k.business_id and s.product_key = k.product_key and s.batch_no = k.batch_no
