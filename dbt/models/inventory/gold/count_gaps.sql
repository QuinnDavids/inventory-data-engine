{# Counted vs calculated, for every count: calculated = the previous count of the same product/batch +
   the movements after it up to this count date. Every gap is shown, none rounded away.
   gap_status: first_count   nothing earlier to compare with (opening stock)
               matched       counted = calculated
               short / over  counted below / above calculated
               not_counted   the product was counted that day, but this batch, which the books say has stock, was not on it.
                             (A product missing from a count altogether is not listed: a partial count cannot be told from a miss.) #}
with events as (
    select
        e.*,
        lag(count_date) over w as prev_count_date,
        lag(counted_qty) over w as prev_counted_qty
    from {{ ref('int_count_events') }} e
    window w as (partition by business_id, product_key, batch_no order by count_date)
),
counted as (
    select
        e.business_id, e.product_key, e.batch_no, e.count_date, e.counted_qty, e.lines_counted,
        e.prev_count_date, e.prev_counted_qty,
        coalesce(sum(m.qty_base_unit), 0) as movements_since_prev
    from events e
    left join {{ ref('fct_stock_movement') }} m
        on m.business_id = e.business_id and m.product_key = e.product_key and m.batch_no = e.batch_no
       and m.movement_date > e.prev_count_date and m.movement_date <= e.count_date
    group by e.business_id, e.product_key, e.batch_no, e.count_date, e.counted_qty, e.lines_counted,
             e.prev_count_date, e.prev_counted_qty
),
count_days as (
    select distinct business_id, product_key, count_date from {{ ref('int_count_events') }}
),
tracked as (
    select business_id, product_key, batch_no, min(count_date) as first_count_date
    from {{ ref('int_count_events') }}
    group by business_id, product_key, batch_no
),
missing as (
    select
        t.business_id, t.product_key, t.batch_no, d.count_date,
        p.count_date as prev_count_date, p.counted_qty as prev_counted_qty
    from tracked t
    join count_days d
        on d.business_id = t.business_id and d.product_key = t.product_key and d.count_date > t.first_count_date
    left join {{ ref('int_count_events') }} c
        on c.business_id = t.business_id and c.product_key = t.product_key and c.batch_no = t.batch_no
       and c.count_date = d.count_date
    join {{ ref('int_count_events') }} p
        on p.business_id = t.business_id and p.product_key = t.product_key and p.batch_no = t.batch_no
       and p.count_date < d.count_date
    where c.count_date is null
    qualify row_number() over (partition by t.business_id, t.product_key, t.batch_no, d.count_date
                               order by p.count_date desc) = 1
),
missing_calc as (
    select
        s.business_id, s.product_key, s.batch_no, s.count_date,
        cast(null as {{ type_double() }}) as counted_qty, 0 as lines_counted,
        s.prev_count_date, s.prev_counted_qty,
        coalesce(sum(m.qty_base_unit), 0) as movements_since_prev
    from missing s
    left join {{ ref('fct_stock_movement') }} m
        on m.business_id = s.business_id and m.product_key = s.product_key and m.batch_no = s.batch_no
       and m.movement_date > s.prev_count_date and m.movement_date <= s.count_date
    group by s.business_id, s.product_key, s.batch_no, s.count_date, s.prev_count_date, s.prev_counted_qty
),
unioned as (
    select * from counted
    union all
    select * from missing_calc where prev_counted_qty + movements_since_prev <> 0
),
calc as (
    select
        *,
        case when prev_count_date is not null then prev_counted_qty + movements_since_prev end as calculated_qty
    from unioned
),
gaps as (
    select
        business_id,
        product_key,
        case when batch_no <> '' then product_key || '|' || batch_no end as batch_key,
        batch_no,
        count_date,
        counted_qty,
        lines_counted,
        prev_count_date,
        prev_counted_qty,
        movements_since_prev,
        calculated_qty,
        case when calculated_qty is not null and counted_qty is not null then counted_qty - calculated_qty end as gap_qty,
        case
            when counted_qty is null then 'not_counted'
            when calculated_qty is null then 'first_count'
            when counted_qty = calculated_qty then 'matched'
            when counted_qty < calculated_qty then 'short'
            else 'over'
        end as gap_status
    from calc
),
list_cost as (
    select g.business_id, g.product_key, g.batch_no, g.count_date, pl.cost_price
    from gaps g
    left join {{ ref('int_price_list') }} pl
        on pl.product_key = g.product_key and g.count_date >= pl.effective_date
    where true
    qualify row_number() over (
        partition by g.business_id, g.product_key, g.batch_no, g.count_date order by pl.effective_date desc
    ) = 1
),
purchase_cost as (
    select g.business_id, g.product_key, g.batch_no, g.count_date, pc.unit_cost
    from gaps g
    left join {{ ref('int_purchase_cost') }} pc
        on pc.product_key = g.product_key and g.count_date >= pc.purchase_date
    where true
    qualify row_number() over (
        partition by g.business_id, g.product_key, g.batch_no, g.count_date order by pc.purchase_date desc
    ) = 1
)
select
    g.*,
    coalesce(pl.cost_price, pc.unit_cost) as unit_cost,
    case when pl.cost_price is not null then 'price_list' when pc.unit_cost is not null then 'last_purchase' end as cost_basis,
    g.gap_qty * coalesce(pl.cost_price, pc.unit_cost) as gap_value
from gaps g
left join list_cost pl
    on pl.business_id = g.business_id and pl.product_key = g.product_key and pl.batch_no = g.batch_no
   and pl.count_date = g.count_date
left join purchase_cost pc
    on pc.business_id = g.business_id and pc.product_key = g.product_key and pc.batch_no = g.batch_no
   and pc.count_date = g.count_date
