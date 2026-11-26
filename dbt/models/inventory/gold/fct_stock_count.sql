select
    count_id,
    business_id,
    product_key,
    case when batch_no <> '' then product_key || '|' || batch_no end as batch_key,
    batch_no,
    location_key,
    count_date,
    qty_base_unit,
    source_file_hash,
    sheet,
    source_row,
    run_id,
    mapping_version
from {{ ref('stg_stock_count') }}
