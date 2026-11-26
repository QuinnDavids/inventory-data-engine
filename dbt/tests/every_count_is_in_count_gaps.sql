{# Gaps are never hidden: every physical count (product, batch, date) appears once in count_gaps with its counted qty. #}
select e.business_id, e.product_key, e.batch_no, e.count_date, e.counted_qty, g.counted_qty as gap_counted_qty
from {{ ref('int_count_events') }} e
left join {{ ref('count_gaps') }} g
    on g.business_id = e.business_id and g.product_key = e.product_key and g.batch_no = e.batch_no and g.count_date = e.count_date
where g.counted_qty is distinct from e.counted_qty
