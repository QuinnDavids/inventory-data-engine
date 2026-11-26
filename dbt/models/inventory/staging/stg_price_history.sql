select
    {{ key(['business_id', 'source_file_hash', 'sheet', 'source_row']) }} as price_id,
    business_id,
    business_id || '|' || variant_id as product_key,
    variant_id,
    effective_date,
    cost_price,
    selling_price,
    source_file_hash,
    sheet,
    source_row,
    run_id,
    mapping_version
from {{ source('clean', 'price_history') }}
where {{ in_businesses() }}
