select
    {{ key(['c.business_id', 'c.source_file_hash', 'c.sheet', 'c.source_row']) }} as count_id,
    c.business_id,
    c.business_id || '|' || c.variant_id as product_key,
    c.variant_id,
    coalesce(nullif(upper(trim(c.batch_no)), ''), '') as batch_no,
    c.expiry_date,
    case when a.location_name is not null then c.business_id || '|' || lower(a.location_name) end as location_key,
    c.count_date,
    c.qty_base_unit,
    c.source_file_hash,
    c.sheet,
    c.source_row,
    c.run_id,
    c.mapping_version
from {{ source('clean', 'stock_count') }} c
left join {{ ref('stg_location_alias') }} a
    on a.business_id = c.business_id and a.written_norm = {{ normalise_spaces('c.location') }}
where {{ in_businesses('c.business_id') }}
