select
    business_id,
    business_id || '|' || variant_id as product_key,
    variant_id,
    name,
    normalised_name,
    size,
    listed,
    run_id
from {{ source('silver', 'product') }}
where {{ in_businesses() }}
