{# Movement history: one row per clean movement row (a transfer is two rows, leg out and leg in). #}
select
    movement_id,
    business_id,
    product_key,
    case when batch_no <> '' then product_key || '|' || batch_no end as batch_key,
    batch_no,
    location_key,
    movement_date,
    movement_type,
    leg,
    qty_base_unit,
    unit_cost,
    unit_price,
    abs(qty_base_unit) * unit_cost as cost_amount,
    abs(qty_base_unit) * unit_price as sales_amount,
    supplier,
    reason,
    source_file_hash,
    sheet,
    source_row,
    run_id,
    mapping_version
from {{ ref('stg_stock_movement') }}
